"""scripts/release/macos.sh with stand-ins for Apple's tools (apple.py).

Every case of the signing plan, and every way it can fail: a secret that does not work
stops the release and never leads to a weaker signature.
"""

from __future__ import annotations

import base64
import json
import plistlib
import re
import struct
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/release/macos.sh"
TOOLS = "security codesign xcrun spctl plutil hdiutil ditto".split()
IDENTITY = "Developer ID Application: Example (BJN7MCFNM8)"
CERTIFICATE = {
    "APPLE_CERTIFICATE": base64.b64encode(b"certificate").decode(),
    "APPLE_CERTIFICATE_PASSWORD": "certificate-password",
}
APPLE_ID = {
    "APPLE_ID": "release@example.com",
    "APPLE_PASSWORD": "app-specific-password",
    "APPLE_TEAM_ID": "BJN7MCFNM8",
}
API_KEY = {
    "APPLE_API_KEY": "KEYID",
    "APPLE_API_ISSUER": "issuer",
    "APPLE_API_PRIVATE_KEY": "PRIVATE stand-in\nwith two lines",
}
PLANS = {
    "notarized with an Apple ID": {
        "PLAN": "notarized",
        "NOTARY": "apple-id",
        **CERTIFICATE,
        **APPLE_ID,
    },
    "notarized with an API key": {
        "PLAN": "notarized",
        "NOTARY": "api-key",
        **CERTIFICATE,
        **API_KEY,
    },
    "developer-id": {"PLAN": "developer-id", "NOTARY": "", **CERTIFICATE},
    "ad-hoc": {"PLAN": "ad-hoc", "NOTARY": ""},
}
NOTARIZED, DEVELOPER_ID, AD_HOC = (
    PLANS[name] for name in ("notarized with an Apple ID", "developer-id", "ad-hoc")
)


@pytest.fixture
def app(tmp_path: Path) -> Path:
    contents = tmp_path / "ALP.app/Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Frameworks").mkdir()
    info = {
        "CFBundleExecutable": "alp-desktop",
        "CFBundleIdentifier": "com.devsolux.alp",
        "CFBundleShortVersionString": "1.2.3",
        "LSMinimumSystemVersion": "10.15",
    }
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    (contents / "readme.txt").write_text("not a program")
    # 64-bit, arm64, an executable or a dynamic library.
    for name, kind in {
        "MacOS/alp-desktop": 2,
        "MacOS/ollama": 2,
        "Frameworks/libhelper.dylib": 6,
    }.items():
        head = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, kind, 0, 0, 0, 0)
        (contents / name).write_bytes(head)
    return contents.parent


@pytest.fixture
def macos(sandbox):
    for name in TOOLS:
        (sandbox.tools / name).symlink_to(Path(__file__).with_name("apple.py"))
    sandbox.env["STATE"] = str(sandbox.folder / "state.json")
    sandbox.env["IDENTITIES"] = json.dumps([IDENTITY])

    def run(*command: str, **env: str):
        return sandbox.run(["bash", str(SCRIPT), *map(str, command)], **env)

    return run


def stopped(result, message: str) -> None:
    assert result.returncode != 0
    assert "::error::" in result.stdout, result.stdout + result.stderr
    assert message in result.stdout


@pytest.mark.parametrize("env", PLANS.values(), ids=PLANS)
def test_each_plan_signs_notarizes_and_packs(macos, sandbox, app, tmp_path, env):
    for command in (["sign", app], ["notarize", app], ["check", app]):
        result = macos(*command, **env)
        assert result.returncode == 0, result.stdout + result.stderr
    folder = tmp_path / "release"
    result = macos("pack", app, "1.2.3", "aarch64", folder, **env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert macos("cleanup", **env).returncode == 0

    signed = [call for call in sandbox.calls if call.startswith("codesign --force")]
    # From the inside out, each program under a name of its own, the app last.
    names = [re.search(r"--identifier (\S+)", call)[1] for call in signed]
    assert sorted(names[:2]) == [
        "com.devsolux.alp.libhelper",
        "com.devsolux.alp.ollama",
    ]
    assert names[2:] == ["com.devsolux.alp", "com.devsolux.alp.dmg"]
    assert not [call for call in signed if "--deep" in call]
    # Only the main program may use the microphone, and only the hardened runtime asks.
    entitled = [name for name, call in zip(names, signed) if "--entitlements" in call]
    assert entitled == ([] if env["PLAN"] == "ad-hoc" else ["com.devsolux.alp"])
    for call in signed:
        hardened = "--options runtime" in call
        if env["PLAN"] == "ad-hoc":
            assert "--sign - " in call and not hardened and "--timestamp" not in call
        else:
            assert f"--sign {'A' * 40} " in call and "--timestamp" in call
            assert hardened is not call.endswith(".dmg")

    submitted = [call for call in sandbox.calls if "notarytool submit" in call]
    stapled = [call for call in sandbox.calls if "stapler staple" in call]
    assert len(submitted) == len(stapled) == (2 if env["PLAN"] == "notarized" else 0)

    assert sorted(file.name for file in folder.iterdir()) == [
        "ALP-1.2.3-macos-aarch64.app.tar.gz",
        "ALP-1.2.3-macos-aarch64.dmg",
    ]
    with tarfile.open(folder / "ALP-1.2.3-macos-aarch64.app.tar.gz") as archive:
        assert {name.split("/")[0] for name in archive.getnames()} == {"ALP.app"}
        assert not [name for name in archive.getnames() if "/._" in name]
    # Neither the certificate, nor the key, nor the keychain stays behind.
    assert not (sandbox.temp / "alp-signing").exists()


@pytest.mark.parametrize("env", PLANS.values(), ids=PLANS)
def test_no_secret_is_printed_or_passed_as_an_argument(macos, sandbox, app, env):
    output = ""
    for command in ("login", "sign", "notarize", "check"):
        result = macos(command, app, **env)
        output += result.stdout + result.stderr
    calls = "\n".join(sandbox.calls)
    for name in ("APPLE_PASSWORD", "APPLE_API_PRIVATE_KEY", "APPLE_CERTIFICATE"):
        if name in env:
            assert env[name] not in output + calls
    if "APPLE_CERTIFICATE_PASSWORD" in env:
        # `security import` offers no other way; the tool reads no input.
        password = env["APPLE_CERTIFICATE_PASSWORD"]
        assert password not in output
        for call in sandbox.calls:
            assert password not in call or call.startswith("security import ")


def test_the_login_check_leaves_nothing_behind(macos, sandbox):
    result = macos("login", **NOTARIZED)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Apple accepted the login" in result.stdout
    assert not (sandbox.temp / "alp-signing").exists()


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"APPLE_CERTIFICATE": ""}, "this step got no certificate"),
        ({"FAIL": "security import"}, "cannot be opened with APPLE_CERTIFICATE_PASS"),
        # -v leaves out an expired one, so nothing is left.
        ({"IDENTITIES": "[]"}, "exactly one valid Developer ID Application"),
        ({"IDENTITIES": json.dumps([IDENTITY] * 2)}, "exactly one valid Developer ID"),
        (
            {"IDENTITIES": '["Apple Development: Example (BJN7MCFNM8)"]'},
            "exactly one valid Developer ID Application",
        ),
        (
            {"IDENTITIES": '["Developer ID Application: Other (OTHERTEAM1)"]'},
            "is not from team BJN7MCFNM8",
        ),
        ({"APPLE_TEAM_ID": "OTHERTEAM1"}, "APPLE_TEAM_ID is not BJN7MCFNM8"),
        ({"NOTARY_LOGIN": "HTTP 401. Invalid credentials."}, "Apple refused the login"),
        (
            {"NOTARY_LOGIN": "Invalid or inaccessible developer team ID"},
            "is not a member of the team",
        ),
        (
            {"NOTARY_LOGIN": "A required agreement is missing or has expired."},
            "agreement is not accepted",
        ),
        ({"NOTARY_LOGIN": "The network was lost"}, "did not accept the login"),
    ],
)
def test_a_secret_that_does_not_work_stops_before_the_build(
    macos, sandbox, app, env, message
):
    stopped(macos("login", **{**NOTARIZED, **env}), message)
    # And it signs nothing: no weaker signature takes its place.
    stopped(macos("sign", app, **{**NOTARIZED, **env}), message)
    assert not [call for call in sandbox.calls if call.startswith("codesign")]


def test_the_login_is_tried_again_only_when_apple_did_not_refuse(macos, sandbox):
    macos("login", **NOTARIZED, NOTARY_LOGIN="The network was lost")
    assert len([c for c in sandbox.calls if "store-credentials" in c]) == 3
    sandbox.log.write_text("")
    macos("login", **NOTARIZED, NOTARY_LOGIN="Invalid credentials")
    assert len([c for c in sandbox.calls if "store-credentials" in c]) == 1


@pytest.mark.parametrize("status", ["Invalid", "Rejected", "In Progress", ""])
def test_a_refused_notarization_stops_the_release(macos, sandbox, app, status):
    assert macos("sign", app, **NOTARIZED).returncode == 0
    result = macos("notarize", app, **NOTARIZED, NOTARY_STATUS=status)
    stopped(result, "Apple did not notarize ALP.app")
    assert ("The binary is not signed." in result.stdout) is bool(status)
    assert not [call for call in sandbox.calls if "stapler staple" in call]


@pytest.mark.parametrize(
    ("signed", "plan", "env", "message"),
    [
        (AD_HOC, DEVELOPER_ID, {}, "not signed with a Developer ID"),
        (AD_HOC, NOTARIZED, {}, "not signed with a Developer ID"),
        (DEVELOPER_ID, AD_HOC, {}, "the plan is an ad-hoc signature"),
        (
            DEVELOPER_ID,
            DEVELOPER_ID,
            {"CHANGE": "TeamIdentifier=BJN7MCFNM8=>TeamIdentifier=OTHER"},
            "not signed by team BJN7MCFNM8",
        ),
        (
            DEVELOPER_ID,
            DEVELOPER_ID,
            {"CHANGE": "0x10000(runtime)=>0x0(none)"},
            "the hardened runtime is off",
        ),
        (
            DEVELOPER_ID,
            DEVELOPER_ID,
            {"CHANGE": "Timestamp=>Signed Time"},
            "the signature has no timestamp",
        ),
        (AD_HOC, AD_HOC, {"CHANGE": "com.devsolux=>com.example"}, "identifier"),
        (AD_HOC, AD_HOC, {"CHANGE": "alp.ollama=>alp"}, "needs its own identifier"),
    ],
)
def test_a_finished_app_that_does_not_match_the_plan_stops(
    macos, app, signed, plan, env, message
):
    assert macos("sign", app, **signed).returncode == 0
    stopped(macos("check", app, **{**plan, **env}), message)


MICROPHONE = (ROOT / "frontend/src-tauri/Entitlements.plist").read_text()


@pytest.mark.parametrize(
    ("env", "program", "entitlements", "message"),
    [
        (DEVELOPER_ID, "alp-desktop", "", "must be its only entitlement"),
        (
            DEVELOPER_ID,
            "alp-desktop",
            MICROPHONE.replace(
                "<dict>", "<dict><key>com.apple.security.cs.allow-jit</key><true/>"
            ),
            "must be its only entitlement",
        ),
        (DEVELOPER_ID, "ollama", MICROPHONE, "ollama: it must have no entitlement"),
        (AD_HOC, "alp-desktop", MICROPHONE, "it must have no entitlement"),
    ],
)
def test_only_the_main_program_may_use_the_microphone(
    macos, sandbox, app, env, program, entitlements, message
):
    assert plistlib.loads(MICROPHONE.encode()) == {
        "com.apple.security.device.audio-input": True
    }
    assert macos("sign", app, **env).returncode == 0
    assert macos("check", app, **env).returncode == 0
    state = Path(sandbox.env["STATE"])
    signatures = json.loads(state.read_text())
    signatures[str((app / "Contents/MacOS" / program).resolve())]["entitlements"] = (
        entitlements
    )
    state.write_text(json.dumps(signatures))
    stopped(macos("check", app, **env), message)


@pytest.mark.parametrize("tool", ["codesign --verify", "xcrun stapler", "spctl"])
def test_a_check_of_apple_that_fails_stops(macos, app, tool):
    assert macos("sign", app, **NOTARIZED).returncode == 0
    assert macos("check", app, **NOTARIZED).returncode == 0
    assert macos("check", app, **NOTARIZED, FAIL=tool).returncode != 0


GH = """
echo "gh $*" >> "$LOG"
if [[ "$1" == api ]]; then
  [[ -n "$RELEASES" ]] || { echo "HTTP 503" >&2; exit 1; }
  echo "$RELEASES"
else
  while [[ $# -gt 0 ]]; do
    case "$1" in --pattern) file="$2" ;; --dir) folder="$2" ;; esac
    shift
  done
  if [[ "$file" == *.dmg ]]; then mkdir "$folder/image"; fi
  mkdir -p "$folder/source/ALP.app/Contents"
  tar -czf "$folder/$file" -C "$folder/source" ALP.app
fi
"""


def _releases(*files: str, tag: str = "v1.0.0") -> str:
    release = {"tag_name": tag, "draft": False, "prerelease": False}
    return json.dumps([[{**release, "assets": [{"name": name} for name in files]}]])


@pytest.mark.parametrize("before", ["none", "ad-hoc", "developer-id", "notarized"])
@pytest.mark.parametrize(
    "env", [AD_HOC, DEVELOPER_ID, NOTARIZED], ids=lambda e: e["PLAN"]
)
def test_a_signature_never_gets_weaker(macos, sandbox, env, before):
    sandbox.tool("gh", GH)
    releases = _releases("ALP-1.0.0-macos-aarch64.app.tar.gz")
    result = macos("compare", "aarch64", **env, PREVIOUS=before, RELEASES=releases)
    order = ["none", "ad-hoc", "developer-id", "notarized"]
    if order.index(env["PLAN"]) < order.index(before):
        stopped(result, "would be signed more weakly")
    else:
        assert result.returncode == 0, result.stdout + result.stderr
    assert f"v1.0.0 is signed: {before}" in result.stdout


@pytest.mark.parametrize(
    "files",
    [
        ["ALP_1.0.0_universal.dmg"],
        ["ALP_1.0.0_aarch64.dmg"],
        ["ALP_universal.app.tar.gz"],
    ],
)
def test_a_release_with_an_old_file_name_counts(macos, sandbox, files):
    sandbox.tool("gh", GH)
    releases = _releases("ALP_1.0.0_x64-setup.exe", *files, tag="desktop-v1.0.0")
    env = {"PREVIOUS": "notarized", "RELEASES": releases}
    result = macos("compare", "aarch64", **DEVELOPER_ID, **env)
    stopped(result, "than desktop-v1.0.0 (notarized)")


def test_without_an_earlier_mac_app_there_is_nothing_to_compare(macos, sandbox):
    sandbox.tool("gh", GH)
    result = macos("compare", "x86_64", **AD_HOC, RELEASES=_releases("ALP.exe"))
    assert result.returncode == 0
    assert "there is nothing to compare" in result.stdout


def test_no_answer_from_github_is_not_taken_for_no_release(macos, sandbox):
    sandbox.tool("gh", GH)
    result = macos("compare", "x86_64", **AD_HOC, RELEASES="")
    assert result.returncode != 0
    assert "cannot list the releases" in result.stderr
