"""Website sign-in: sign_in, and the API-token check it reports."""
import asyncio
import json
import os
import sys

from .. import apix, audit, credentials, pacing, public_api
from ..app import SIGN_IN, logger, tool
from ..formatting import failure

# Configuration
LOGIN_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "login.py")
LOGIN_TIMEOUT = 330  # seconds; the script itself gives up after 300

# === WEBSITE SESSION (website API) ===

async def run_login_script():
    """Run login.py in its own process; returns (ok, message)."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, LOGIN_SCRIPT,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=LOGIN_TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        return False, "The sign-in window didn't finish in time."
    lines = [l for l in out.decode(errors="replace").splitlines() if l.strip()]
    try:
        status = json.loads(lines[-1])
        return bool(status.get("ok")), str(status.get("message", ""))
    except (IndexError, ValueError):
        return False, f"The sign-in helper stopped unexpectedly (exit code {proc.returncode})."

def cleared(result):
    """The answer to clear=true. The server is only signed out when no session is left anywhere it looks."""
    if result == "failed":
        return ("❌ The Buxfer website session couldn't be removed from the keyring, so the server may still be signed in. "
                "Unlock the keyring and try again, or the person can delete the entry `web-session` of `buxfer-mcp` there.")
    text = ("Buxfer website session removed from the keyring." if result == "removed"
            else "There was no Buxfer website session in the keyring.")
    if credentials.session_in_env():
        return (f"⚠️ {text} But the server is still signed in: the app's config has a session in "
                f"{credentials.SESSION_ENV}. The person has to remove that line and restart the app.")
    return f"{'✅' if result == 'removed' else 'ℹ️'} {text}"

@tool(name="sign_in", title="Sign in to Buxfer", annotations=SIGN_IN)
async def sign_in(clear: bool = False) -> str:
    """Sign in to Buxfer's website, which every other tool needs, except for a few reads that can fall back to an API token. Opens a browser window on the person's computer at Buxfer's login page; the person signs in there themselves (Claude never sees the password), and the session is saved in the OS keyring. Takes up to 5 minutes while waiting for the person. With clear=true, removes the saved session instead. Also reports whether that API token, if there is one, works."""
    if clear:
        return cleared(credentials.clear_session())

    session_text = None
    if credentials.get_session():
        try:
            await apix.session_user()
            session_text = "✅ Already signed in to Buxfer's website."
        except apix.SessionError:
            pass  # expired: sign in again
        except apix.RefusedError:
            logger.warning("Buxfer refused the session check")
        except Exception as e:  # says nothing about the session, so don't ask for a new one
            return failure(e, "❌ Couldn't check the Buxfer session:") + "\n\nThe session was kept. If this goes on, " + (
                f"the person can remove {credentials.SESSION_ENV} from the app's config and restart the app; sign_in then "
                "opens the sign-in window." if credentials.session_source() == "config" else
                "sign_in with clear=true removes it, and sign_in then opens the sign-in window.")

    if session_text is None:
        logger.info("Opening Buxfer sign-in window")
        ok, message = await run_login_script()
        session_text = ("✅ " if ok else "❌ ") + message

    return "\n".join((session_text, await token_status(), audit.status_line()))

TOKEN_HELP = "see the README, 'Save your API token'"

async def token_status():
    """One line on the API token (the public-API fallback): present, where from, and valid."""
    source = credentials.token_source()
    if not source:
        return ("ℹ️ No Buxfer API token. That's fine while you're signed in: every tool uses the website session. "
                f"The token is only a fallback for some reads when the session has expired ({TOKEN_HELP}).")
    try:
        await public_api.make_buxfer_request("GET", "tags")
    except pacing.BusyError as e:  # says nothing about the token
        return f"⚠️ Couldn't check the Buxfer API token: {e}"
    except Exception:
        return f"⚠️ The Buxfer API token was refused or couldn't be checked ({TOKEN_HELP})."
    if source == "keyring":
        return "✅ API token OK (from the OS keyring)."
    return f"✅ API token OK, but it's in the Claude config as plain text ({TOKEN_HELP})."
