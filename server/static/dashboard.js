const POLL_INTERVAL_MS = 5000;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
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

    const tally = el("div", "vote-tally");
    const votes = record.votes || {};
    for (const nodeId of ["client1", "client2", "client3", "client4"]) {
      const vote = votes[nodeId];
      if (!vote) {
        tally.appendChild(el("span", "vote-chip awaiting", `${nodeId}: awaiting`));
      } else {
        tally.appendChild(el("span", `vote-chip ${vote.vote}`, `${nodeId}: ${vote.vote}`));
      }
    }
    card.appendChild(tally);
    container.appendChild(card);
  }
}

function renderHistory(proposals) {
  const container = document.getElementById("history-list");
  container.innerHTML = "";
  const entries = Object.entries(proposals);
  if (entries.length === 0) {
    container.appendChild(el("div", "empty", "No resolved proposals yet."));
    return;
  }
  for (const [id, record] of entries) {
    const card = el("div", "proposal-card");
    card.appendChild(el("div", "title", proposalTitle(record.proposal)));
    card.appendChild(el("div", "meta", id));
    card.appendChild(el("div", `status-badge ${record.status}`, record.status));

    const tally = el("div", "vote-tally");
    for (const [nodeId, vote] of Object.entries(record.votes || {})) {
      tally.appendChild(el("span", `vote-chip ${vote.vote}`, `${nodeId}: ${vote.vote}`));
    }
    card.appendChild(tally);

    if (record.certificate) {
      card.appendChild(el("div", "meta", `certificate: ${record.certificate.certificate_hash}`));
    }
    container.appendChild(card);
  }
}

function renderIntegrity(data) {
  document.getElementById("root-value").textContent = data.root || "empty";

  const grid = document.getElementById("integrity-grid");
  grid.innerHTML = "";
  for (const [nodeId, status] of Object.entries(data.validators || {})) {
    const card = el("div", "integrity-card");
    if (status.error) {
      card.classList.add("unreachable");
      card.appendChild(el("div", "node", nodeId));
      card.appendChild(el("div", "", "unreachable"));
    } else {
      if (status.alert) card.classList.add("alert");
      card.appendChild(el("div", "node", nodeId));
      card.appendChild(el("div", "", `root: ${status.last_signed_root || "none"}`));
      card.appendChild(el("div", "", status.alert ? `alert: ${status.alert}` : "ok"));
    }
    grid.appendChild(card);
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
      fetch("/api/resolved"),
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

refresh();
setInterval(refresh, POLL_INTERVAL_MS);
