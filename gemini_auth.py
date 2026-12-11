"""Google OAuth with local, one-time pairing and Windows-encrypted credentials."""

import hashlib
import json
import secrets
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import win32crypt
from fastmcp.server.auth.providers.in_memory import InMemoryOAuthProvider
from mcp.server.auth.provider import AccessToken, AuthorizeError, RefreshToken, RegistrationError
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull


GOOGLE_CALLBACKS = {
    "oauth-redirect.googleusercontent.com",
    "oauth-redirect-sandbox.googleusercontent.com",
    "oauth-redirect-test.googleusercontent.com",
}
PAIRING_SECONDS = 300


def is_google_callback(url):
    parts = urlsplit(str(url))
    return (
        parts.scheme == "https" and parts.hostname in GOOGLE_CALLBACKS and parts.port in (None, 443)
        and not parts.username and not parts.password and parts.path.startswith(("/r/", "/a/"))
        and not parts.fragment
    )


def write_local(path, data):
    path.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(data)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def enable_pairing(directory):
    write_local(directory / "gemini-pairing.txt", str(time.time() + PAIRING_SECONDS).encode("ascii"))


class GeminiAuthorization(InMemoryOAuthProvider):
    def __init__(self, origin, private_dir, claude_hash, approve):
        super().__init__(
            base_url=origin,
            client_registration_options=ClientRegistrationOptions(enabled=True),
            revocation_options=RevocationOptions(enabled=True),
        )
        self.pairing = private_dir / "gemini-pairing.txt"
        self.store = private_dir / "gemini-oauth.dpapi"
        self.claude_hash = claude_hash
        self.approve = approve
        self.restore()

    def restore(self):
        try:
            encrypted = self.store.read_bytes()
        except FileNotFoundError:
            return
        _, plaintext = win32crypt.CryptUnprotectData(encrypted, None, None, None, 1)
        state = json.loads(plaintext)
        self.clients.update({k: OAuthClientInformationFull.model_validate(v) for k, v in state["clients"].items()})
        self.access_tokens.update({k: AccessToken.model_validate(v) for k, v in state["access"].items()})
        self.refresh_tokens.update({k: RefreshToken.model_validate(v) for k, v in state["refresh"].items()})
        self._access_to_refresh_map.update(state["access_to_refresh"])
        self._refresh_to_access_map.update(state["refresh_to_access"])

    def persist(self):
        state = {
            "clients": {k: v.model_dump(mode="json") for k, v in self.clients.items()},
            "access": {k: v.model_dump(mode="json") for k, v in self.access_tokens.items()},
            "refresh": {k: v.model_dump(mode="json") for k, v in self.refresh_tokens.items()},
            "access_to_refresh": self._access_to_refresh_map,
            "refresh_to_access": self._refresh_to_access_map,
        }
        encrypted = win32crypt.CryptProtectData(json.dumps(state).encode(), "PC MCP Bridge Gemini", None, None, None, 1)
        write_local(self.store, encrypted)

    def pairing_enabled(self):
        try:
            return float(self.pairing.read_text(encoding="ascii")) > time.time()
        except (OSError, ValueError):
            return False

    async def register_client(self, client_info):
        callbacks = client_info.redirect_uris or []
        if not callbacks or not all(is_google_callback(uri) for uri in callbacks):
            raise RegistrationError("invalid_redirect_uri", "Use an official Gemini OAuth callback.")
        if not self.pairing_enabled() or len(self.clients) >= 32:
            raise RegistrationError("invalid_client_metadata", "Enable Gemini pairing on the PC before connecting.")
        await super().register_client(client_info)

    async def authorize(self, client, params):
        if not self.pairing_enabled() or not is_google_callback(params.redirect_uri):
            raise AuthorizeError("access_denied", "Run Start.ps1 PairGemini on the PC before connecting.")
        self.pairing.unlink(missing_ok=True)
        approved = await self.approve(
            "Google Gemini is asking to connect to PC MCP Bridge.\n\n"
            "Gemini can read files from the configured shared folder. File changes and terminal actions still require approval on this PC.\n\n"
            "Approve only if you just started connecting Gemini. Pair this account?"
        )
        if not approved:
            raise AuthorizeError("access_denied", "The Windows user did not approve pairing.")
        return await super().authorize(client, params)

    async def exchange_authorization_code(self, client, authorization_code):
        result = await super().exchange_authorization_code(client, authorization_code)
        self.persist()
        return result

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        result = await super().exchange_refresh_token(client, refresh_token, scopes)
        self.persist()
        return result

    async def revoke_token(self, token):
        await super().revoke_token(token)
        self.persist()

    async def load_access_token(self, token):
        if self.claude_hash and len(token) == 43:
            key_hash = hashlib.sha256(token.encode("utf-8")).digest()
            if secrets.compare_digest(key_hash, self.claude_hash):
                return AccessToken(token=token, client_id="claude-connector", scopes=[])
        return await super().load_access_token(token)
