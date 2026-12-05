import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


private_key = ec.generate_private_key(ec.SECP256R1())
private_der = private_key.private_bytes(
    encoding=serialization.Encoding.DER,
    format=serialization.PrivateFormat.PKCS8,
    encryption_algorithm=serialization.NoEncryption(),
)
public_point = private_key.public_key().public_bytes(
    encoding=serialization.Encoding.X962,
    format=serialization.PublicFormat.UncompressedPoint,
)

print(f"PUSH_VAPID_PUBLIC_KEY={base64.urlsafe_b64encode(public_point).decode().rstrip('=')}")
print(f"PUSH_VAPID_PRIVATE_KEY={base64.b64encode(private_der).decode()}")
