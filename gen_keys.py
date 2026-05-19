import os
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import load_pem_private_key

key_dir = os.path.expanduser("~/app/keys")
os.makedirs(key_dir, exist_ok=True)

priv_path = os.path.join(key_dir, "private.pem")
pub_path  = os.path.join(key_dir, "public.pem")

if not os.path.exists(priv_path):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with open(priv_path, "wb") as f:
        f.write(private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption()
        ))
    os.chmod(priv_path, 0o600)
    pub = private_key.public_key()
else:
    with open(priv_path, "rb") as f:
        private_key = load_pem_private_key(f.read(), password=None)
    pub = private_key.public_key()

pub_pem = pub.public_bytes(
    serialization.Encoding.PEM,
    serialization.PublicFormat.SubjectPublicKeyInfo
).decode()

with open(pub_path, "w") as f:
    f.write(pub_pem)

print(pub_pem.strip())
