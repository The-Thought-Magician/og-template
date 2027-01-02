# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Python client (firebase-admin) and the client calls of the web SDK (REST)
against
a running server. Admin calls use a service account file of our own key with the identity prefix;
the client calls use the project's API key from initializeAuth.

Environment: CLOUD_IDENTITY_URL (the server, for example http://127.0.0.1:8200) and
CLOUD_IDENTITY_KEY_FILE (the service account file the keys step wrote). The project is `p1`.
The run is made once, at the end of the work, by the main session; it is not part of the tests.
"""

import os
import sys
import time

import firebase_admin
import httpx
from firebase_admin import _token_gen, _user_mgt, auth, credentials
from google.auth.transport.requests import Request as GoogleRequest

BASE = os.environ.get("CLOUD_IDENTITY_URL", "http://127.0.0.1:8200").rstrip("/")
KEY_FILE = os.environ["CLOUD_IDENTITY_KEY_FILE"]
PROJECT = "p1"
EMAIL = f"live-{int(time.time())}@example.test"
PASSWORD = "correct horse battery"


def main() -> int:
    # The admin client reads its base address from this class attribute; the rest is the official
    # code.
    _user_mgt.UserManager.ID_TOOLKIT_URL = f"{BASE}/v1"
    cert_path = "/robot/v1/metadata/x509/securetoken@system.gserviceaccount.com"
    _token_gen.ID_TOKEN_CERT_URI = f"{BASE}{cert_path}"
    app = firebase_admin.initialize_app(
        credentials.Certificate(KEY_FILE), {"projectId": PROJECT}, "live"
    )
    credential = app.credential.get_credential()
    credential.refresh(GoogleRequest())
    bearer = {"Authorization": f"Bearer {credential.token}"}
    with httpx.Client(base_url=BASE, timeout=30) as web:
        # The admin initializes the project and reads the key the client needs.
        admin = web.post(
            f"/v2/projects/{PROJECT}/identityPlatform:initializeAuth", json={}, headers=bearer
        )
        print("initializeAuth", admin.status_code)
        key = admin.json().get("apiKey", "")
        user = auth.create_user(email=EMAIL, password=PASSWORD, uid=None, app=app)
        print("create_user", bool(user.uid))
        fetched = auth.get_user(user.uid, app=app)
        print("get_user", fetched.email == EMAIL)
        signed = web.post(
            f"/v1/accounts:signInWithPassword?key={key}",
            json={"email": EMAIL, "password": PASSWORD, "returnSecureToken": True},
        )
        print("signInWithPassword", signed.status_code)
        token = signed.json().get("idToken", "")
        refreshed = web.post(
            f"/v1/token?key={key}",
            content=(
                f"grant_type=refresh_token&refresh_token={signed.json().get('refreshToken', '')}"
            ),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        print("token refresh", refreshed.status_code)
        checked = auth.verify_id_token(token, app=app, check_revoked=False)
        print("verify_id_token", checked.get("email") == EMAIL)
        auth.delete_user(user.uid, app=app)
        print("delete_user ok")
    firebase_admin.delete_app(app)
    return 0


if __name__ == "__main__":
    sys.exit(main())
