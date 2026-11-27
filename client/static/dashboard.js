const POLL_INTERVAL_MS = 5000;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

async function castVote(proposalId, vote, button) {
  button.disabled = true;
  try {
    const resp = await fetch("/api/cast-vote", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ proposal_id: proposalId, vote }),
    });
    await resp.json();
  } catch (err) {
    console.error("cast-vote failed", err);
  }
  refresh();
}

function proposalTitle(proposal) {
  if (proposal.type === "dataset") {
    return `[dataset] ${proposal.dataset_name}`;
  }
  return `${proposal.name} v${proposal.version}`;
}

function renderPending(proposals) {
  const container = document.getElementById("pending-list");
  container.innerHTML = "";
  const entries = Object.entries(proposals);
  if (entries.length === 0) {
    container.appendChild(el("div", "empty", "No pending proposals."));
    return;
  }

  for (const [id, record] of entries) {
    const card = el("div", "proposal-card");
    card.appendChild(el("div", "title", proposalTitle(record.proposal)));
    card.appendChild(el("div", "meta", id));

    const findingsBox = el("div", "meta", "Loading auto-check findings…");
    card.appendChild(findingsBox);

    fetch(`/api/precheck/${id}`)
      .then((r) => r.json())
      .then((data) => {
        findingsBox.innerHTML = "";
        if (data.error) {
          findingsBox.textContent = `Could not load auto-check findings: ${data.error}`;
          return;
        }
        findingsBox.appendChild(el("div", "meta", `Auto-check: ${data.decision || "unknown"}`));
        const list = el("ul", "findings-list");
        for (const reason of data.reasons || []) {
          list.appendChild(el("li", "", reason));
        }
        findingsBox.appendChild(list);
      })
      .catch(() => {
        findingsBox.textContent = "Could not load auto-check findings.";
      });

    const toggle = el("button", "raw-toggle", "view raw proposal JSON");
    const rawBox = el("pre", "raw-json", JSON.stringify(record.proposal, null, 2));
    toggle.addEventListener("click", () => rawBox.classList.toggle("open"));
    card.appendChild(toggle);
    card.appendChild(rawBox);

    const myVote = (record.votes || {})[window.NODE_ID];
    if (myVote) {
      card.appendChild(el("div", `vote-chip ${myVote.vote}`, `my vote: ${myVote.vote} — awaiting other validators`));
    } else {
      const actions = el("div", "vote-actions");
      const approveBtn = el("button", "approve", "Approve");
      const rejectBtn = el("button", "reject", "Reject");
      approveBtn.addEventListener("click", () => castVote(id, "approve", approveBtn));
      rejectBtn.addEventListener("click", () => castVote(id, "reject", rejectBtn));
      actions.appendChild(approveBtn);
      actions.appendChild(rejectBtn);
      card.appendChild(actions);
    }

    container.appendChild(card);
  }
}

function renderHistory(proposals) {
  const container = document.getElementById("history-list");
  container.innerHTML = "";
  const entries = Object.entries(proposals);
  if (entries.length === 0) {
    container.appendChild(el("div", "empty", "No votes cast yet."));
    return;
  }
  for (const [id, record] of entries) {
    const card = el("div", "proposal-card");
    card.appendChild(el("div", "title", proposalTitle(record.proposal)));
    card.appendChild(el("div", `status-badge ${record.status}`, record.status));
    const myVote = (record.votes || {})[window.NODE_ID];
    if (myVote) {
      card.appendChild(el("div", `vote-chip ${myVote.vote}`, `my vote: ${myVote.vote}`));
    }
    container.appendChild(card);
  }
}

function renderIntegrity(status) {
  const detail = document.getElementById("integrity-detail");
  detail.innerHTML = "";
  detail.appendChild(el("div", "", `last signed root: ${status.last_signed_root || "none"}`));
  detail.appendChild(el("div", "", `last signed at: ${status.last_signed_at || "never"}`));
  const alertValue = document.getElementById("alert-value");
  if (status.alert) {
    alertValue.textContent = `ALERT: ${status.alert}`;
    detail.classList.add("alert");
  } else {
    alertValue.textContent = "ok";
    detail.classList.remove("alert");
  }
}

function renderApprovedDatasets(datasets) {
  const container = document.getElementById("approved-datasets-list");
  container.innerHTML = "";
  const entries = Object.entries(datasets);
  if (entries.length === 0) {
    container.appendChild(el("div", "empty", "No datasets approved yet."));
    return;
  }
  for (const [name, hash] of entries) {
    const card = el("div", "proposal-card");
    card.appendChild(el("div", "title", name));
    card.appendChild(el("div", "meta", hash));
    container.appendChild(card);
  }
}

async function refresh() {
  try {
    const [pendingResp, historyResp, integrityResp, datasetsResp] = await Promise.all([
      fetch("/api/pending"),
      fetch("/api/my-history"),
      fetch("/api/integrity"),
      fetch("/api/approved-datasets"),
    ]);
    renderPending(await pendingResp.json());
    renderHistory(await historyResp.json());
    renderIntegrity(await integrityResp.json());
    renderApprovedDatasets(await datasetsResp.json());
  } catch (err) {
    console.error("refresh failed", err);
  }
}

document.getElementById("propose-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const data = new FormData(form);
  const proposal = {
    type: "model",
    name: data.get("name"),
    version: data.get("version"),
    model_hash: data.get("model_hash"),
    model_url: data.get("model_url"),
    dataset_name: data.get("dataset_name"),
    dataset_hash: data.get("dataset_hash"),
    dataset_signature: data.get("dataset_signature"),
    training_env: {
      python_version: data.get("python_version"),
      framework: data.get("framework"),
      framework_version: data.get("framework_version"),
      packages_hash: data.get("packages_hash"),
    },
    metrics: {
      accuracy: parseFloat(data.get("accuracy")),
      loss: parseFloat(data.get("loss")),
    },
  };

  const resultBox = document.getElementById("propose-result");
  resultBox.textContent = "Submitting…";
  try {
    const resp = await fetch("/api/propose", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ proposal }),
    });
    const body = await resp.json();
    resultBox.textContent = resp.ok
      ? `Submitted. proposal_id: ${body.proposal_id}`
      : `Error: ${body.error || "submission failed"}`;
    if (resp.ok) {
      form.reset();
      refresh();
    }
  } catch (err) {
    resultBox.textContent = `Error: ${err}`;
  }
});

document.getElementById("propose-dataset-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const data = new FormData(form);
  const proposal = {
    type: "dataset",
    dataset_name: data.get("dataset_name"),
    dataset_hash: data.get("dataset_hash"),
    dataset_url: data.get("dataset_url"),
  };

  const resultBox = document.getElementById("propose-dataset-result");
  resultBox.textContent = "Submitting…";
  try {
    const resp = await fetch("/api/propose", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ proposal }),
    });
    const body = await resp.json();
    resultBox.textContent = resp.ok
      ? `Submitted. proposal_id: ${body.proposal_id}`
      : `Error: ${body.error || "submission failed"}`;
    if (resp.ok) {
      form.reset();
      refresh();
    }
  } catch (err) {
    resultBox.textContent = `Error: ${err}`;
  }
});

refresh();
setInterval(refresh, POLL_INTERVAL_MS);
