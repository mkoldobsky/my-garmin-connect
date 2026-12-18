# /// script
# requires-python = ">=3.11"
# dependencies = ["garminconnect>=0.3.22,<0.4"]
# ///
"""Login único a Garmin Connect. Guarda tokens en ~/.garminconnect (o $GARMINTOKENS).

La contraseña se pide por teclado y no se guarda: solo quedan los tokens.
"""

import getpass
import os
from pathlib import Path

from garminconnect import Garmin

tokenstore = Path(os.path.expanduser(os.getenv("GARMINTOKENS", "~/.garminconnect")))
tokenstore.mkdir(mode=0o700, parents=True, exist_ok=True)

email = input("Email de Garmin Connect: ").strip()
password = getpass.getpass("Contraseña (no se muestra ni se guarda): ")

g = Garmin(email, password, prompt_mfa=lambda: input("Código MFA: ").strip())
g.login(str(tokenstore))
g.client.dump(str(tokenstore))

for f in tokenstore.iterdir():
    f.chmod(0o600)

print(f"Listo, conectado como {g.get_full_name()}. Tokens guardados en {tokenstore}")
