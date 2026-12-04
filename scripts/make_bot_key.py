"""Make a Web Bot Auth key for CompetitorWatchBot (see SETUP.md, Step 5a).

    python3 scripts/make_bot_key.py

Prints a WEB_BOT_AUTH_KEY value. Put it in the server's environment, never in git. Anyone with it can
sign requests as our bot. To rotate, make a new one and redeploy.
"""
import base64
import secrets

if __name__ == "__main__":
    print("WEB_BOT_AUTH_KEY=" + base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("="))
