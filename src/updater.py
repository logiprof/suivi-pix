"""Mise a jour de Suivi Pix depuis l'app.

1. Lit la derniere Release publique de logiprof/suivi-pix sur GitHub.
2. Si elle est plus recente, telecharge Suivi-Pix-macOS.zip et le decompresse.
3. Lance un petit script qui attend la fermeture de l'app, remplace
   « Suivi Pix.app » par la nouvelle version et la rouvre.
Les reglages (Application Support) ne sont pas touches.
"""
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

REPO = "logiprof/suivi-pix"
FEED = os.environ.get("SUIVI_PIX_UPDATE_FEED") or "https://api.github.com/repos/%s/releases/latest" % REPO
RELEASES_PAGE = "https://github.com/%s/releases/latest" % REPO
ASSET = "Suivi-Pix-macOS.zip"
UA = "SuiviPix-updater"


class UpdateError(Exception):
    pass


def parse_version(v):
    nums = re.findall(r"\d+", str(v or ""))
    return tuple(int(n) for n in nums[:3]) + (0,) * (3 - len(nums[:3]))


def _get(url, accept="application/json", timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLError) and shutil.which("curl"):
            return _curl(url, accept, timeout)
        if isinstance(e, urllib.error.HTTPError) and e.code == 404:
            raise UpdateError("Aucune version publiée pour l'instant.")
        raise UpdateError("Impossible de joindre GitHub (%s)." % getattr(e, "reason", e))
    except ssl.SSLError:
        if shutil.which("curl"):
            return _curl(url, accept, timeout)
        raise


def _curl(url, accept, timeout):
    p = subprocess.run(["curl", "-fsSL", "--max-time", str(timeout * 6), "-H", "User-Agent: " + UA, "-H", "Accept: " + accept, url],
                       capture_output=True, timeout=timeout * 6 + 10)
    if p.returncode != 0:
        if b"404" in p.stderr:
            raise UpdateError("Aucune version publiée pour l'instant.")
        raise UpdateError("Impossible de joindre GitHub (%s)." % p.stderr.decode("utf-8", "replace").strip())
    return p.stdout


def check(current):
    data = json.loads(_get(FEED).decode("utf-8"))
    tag = data.get("tag_name") or ""
    asset = next((a for a in data.get("assets") or [] if a.get("name") == ASSET), None)
    latest = tag.lstrip("vV")
    return {
        "current": current,
        "latest": latest,
        "newer": bool(latest) and parse_version(latest) > parse_version(current) and asset is not None,
        "notes": (data.get("body") or "").strip()[:2000],
        "page": data.get("html_url") or RELEASES_PAGE,
        "asset_url": asset.get("browser_download_url") if asset else "",
        "published": data.get("published_at") or "",
    }


def app_bundle():
    """Chemin de « Suivi Pix.app » quand l'app construite tourne, sinon None."""
    if not getattr(sys, "frozen", False) or sys.platform != "darwin":
        return None
    path = os.path.abspath(os.path.join(os.path.dirname(sys.executable), "..", ".."))
    return path if path.endswith(".app") else None


def can_self_update():
    app = app_bundle()
    if not app:
        return False, "La mise à jour automatique ne fonctionne que dans l'app installée sur le Mac."
    if "/AppTranslocation/" in app:
        return False, ("macOS fait tourner l'app depuis un dossier temporaire protégé. Glissez « Suivi Pix » dans le dossier "
                       "Applications, rouvrez-la depuis là, puis relancez la mise à jour.")
    parent = os.path.dirname(app)
    if not (os.access(parent, os.W_OK) and os.access(app, os.W_OK)):
        return False, "Suivi Pix n'a pas le droit de se remplacer dans « %s »." % parent
    return True, ""


SCRIPT = r'''#!/bin/bash
# Remplace l'app une fois qu'elle est fermee, puis la rouvre.
OLD="$1"; NEW="$2"; PID="$3"
for i in $(seq 1 120); do kill -0 "$PID" 2>/dev/null || break; sleep 0.5; done
BAK="$(dirname "$OLD")/.Suivi Pix (ancienne version).app"
rm -rf "$BAK"
if mv "$OLD" "$BAK" && mv "$NEW" "$OLD"; then
  xattr -dr com.apple.quarantine "$OLD" 2>/dev/null
  rm -rf "$BAK"
  echo "mise a jour installee"
else
  [ -d "$BAK" ] && [ ! -d "$OLD" ] && mv "$BAK" "$OLD"
  echo "ECHEC du remplacement, ancienne version remise"
fi
open "$OLD"
'''


def install(asset_url, log=print):
    ok, why = can_self_update()
    if not ok:
        raise UpdateError(why)
    app = app_bundle()
    work = tempfile.mkdtemp(prefix="suivi-pix-maj-")
    zip_path = os.path.join(work, ASSET)
    log("telechargement de la mise a jour")
    data = _get(asset_url, accept="application/octet-stream", timeout=60)
    if not data.startswith(b"PK"):
        raise UpdateError("Le fichier téléchargé n'est pas valide.")
    with open(zip_path, "wb") as f:
        f.write(data)
    out = os.path.join(work, "x")
    os.makedirs(out)
    p = subprocess.run(["/usr/bin/ditto", "-x", "-k", zip_path, out], capture_output=True)
    if p.returncode != 0:
        raise UpdateError("Décompression impossible (%s)." % p.stderr.decode("utf-8", "replace").strip())
    new_app = None
    for root, dirs, _files in os.walk(out):
        for d in dirs:
            if d == "Suivi Pix.app":
                new_app = os.path.join(root, d)
                break
        if new_app:
            break
    if not new_app or not os.path.isfile(os.path.join(new_app, "Contents", "MacOS", "Suivi Pix")):
        raise UpdateError("La nouvelle version ne contient pas l'app attendue.")
    # Meme volume que l'app installee : le remplacement est instantane
    staged = os.path.join(os.path.dirname(app), ".Suivi Pix (nouvelle version).app")
    shutil.rmtree(staged, ignore_errors=True)
    subprocess.run(["/usr/bin/ditto", new_app, staged], check=True)
    script = os.path.join(work, "remplacer.sh")
    with open(script, "w") as f:
        f.write(SCRIPT)
    os.chmod(script, 0o755)
    logf = open(os.path.join(work, "remplacer.log"), "w")
    subprocess.Popen(["/bin/bash", script, app, staged, str(os.getpid())], stdout=logf, stderr=logf,
                     start_new_session=True, close_fds=True)
    log("mise a jour prete, redemarrage")
    return {"app": app}
