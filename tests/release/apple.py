#!/usr/bin/env python3
"""Stands in for Apple's command line tools in test_macos.py, under each of their names.

It remembers how each file was signed, so signing and checking have to fit together.
Environment: LOG, STATE (a JSON file), IDENTITIES (what the certificate holds), FAIL
(the start of a call that fails), NOTARY_LOGIN and NOTARY_STATUS (Apple's answers),
CHANGE ("a=>b" in what codesign shows) and PREVIOUS (how the newest release is signed).
"""

import json
import os
import plistlib
import sys
from pathlib import Path

tool, args = Path(sys.argv[0]).name, sys.argv[1:]
call = " ".join([tool, *args])
with open(os.environ["LOG"], "a") as log:
    log.write(call + "\n")
if os.environ.get("FAIL") and call.startswith(os.environ["FAIL"]):
    sys.exit(f"{tool}: failed as asked")

state_file = Path(os.environ["STATE"])
state = json.loads(state_file.read_text()) if state_file.exists() else {}


def option(name):
    return args[args.index(name) + 1] if name in args else None


def display(signature):
    lines = [f"Identifier={signature['identifier']}"]
    if signature["identity"] == "-":
        lines += [
            "CodeDirectory v=20400 size=1 flags=0x2(adhoc) location=embedded",
            "Signature=adhoc",
            "TeamIdentifier=not set",
        ]
    else:
        flags = "0x10000(runtime)" if signature["runtime"] else "0x0(none)"
        lines += [
            f"CodeDirectory v=20500 size=1 flags={flags} hashes=1+7 location=embedded",
            "Authority=Developer ID Application: Example (BJN7MCFNM8)",
            "Authority=Apple Root CA",
            "Timestamp=24 Dec 2026 at 15:00:00" if signature["timestamp"] else "",
            "TeamIdentifier=BJN7MCFNM8",
        ]
    text = "\n".join(lines) + "\n"
    if os.environ.get("CHANGE"):
        text = text.replace(*os.environ["CHANGE"].split("=>"))
    return text


PREVIOUS = {
    "ad-hoc": {"identity": "-"},
    "developer-id": {"identity": "A" * 40, "runtime": True, "timestamp": True},
    "notarized": {"identity": "A" * 40, "runtime": True, "timestamp": True},
}


def signature_of(path):
    if "alp-previous" in path:
        kind = os.environ["PREVIOUS"]
        return PREVIOUS.get(kind) and {"identifier": "x", **PREVIOUS[kind]}
    if os.path.isdir(path):
        path = str(Path(path) / "Contents/MacOS/alp-desktop")
    return state.get(os.path.realpath(path))


match tool:
    case "plutil":
        # plutil -extract KEY raw FILE
        file = args[3]
        if file == "-":
            values = json.loads(sys.stdin.read() or "{}")
        else:
            values = plistlib.loads(Path(file).read_bytes())
        if args[1] not in values:
            sys.exit(1)
        print(values[args[1]])
    case "security":
        match args[0]:
            case "create-keychain":
                Path(args[-1]).write_text("keychain")
            case "delete-keychain":
                Path(args[-1]).unlink()
            case "list-keychains" if "-s" not in args:
                print('    "/Users/someone/Library/Keychains/login.keychain-db"')
            case "find-identity":
                found = json.loads(os.environ["IDENTITIES"])
                for number, name in enumerate(found, 1):
                    print(f'  {number}) {"A" * 40} "{name}"')
                print(f"     {len(found)} valid identities found")
    case "codesign":
        path = args[-1]
        if "--sign" in args:
            signature = {
                "identity": option("--sign"),
                "identifier": option("--identifier"),
                "runtime": option("--options") == "runtime",
                "timestamp": "--timestamp" in args,
                "entitlements": Path(option("--entitlements")).read_text()
                if "--entitlements" in args
                else "",
            }
            if os.path.isdir(path):
                path = str(Path(path) / "Contents/MacOS/alp-desktop")
            state[os.path.realpath(path)] = signature
            state_file.write_text(json.dumps(state))
        elif signature_of(path) is None:
            sys.exit(f"{path}: code object is not signed at all")
        elif "--entitlements" in args:
            sys.stdout.write(signature_of(path)["entitlements"])
        elif "--display" in args:
            sys.stderr.write(display(signature_of(path)))
    case "xcrun":
        match args[:2]:
            case ["notarytool", "store-credentials"]:
                # The password comes over the input, never as an argument.
                if "--key" in args:
                    assert "PRIVATE" in Path(option("--key")).read_text()
                else:
                    assert sys.stdin.readline() == "app-specific-password\n"
                answer = os.environ.get("NOTARY_LOGIN")
                if answer:
                    print(answer)
                    sys.exit(1)
            case ["notarytool", "submit"]:
                status = os.environ.get("NOTARY_STATUS", "Accepted")
                if not status:
                    sys.exit("The network connection was lost.")
                print(json.dumps({"id": "submission-1", "status": status}))
            case ["notarytool", "log"]:
                print('{"issues": ["The binary is not signed."]}')
            case ["stapler", "validate"]:
                if "alp-previous" in args[2]:
                    sys.exit(os.environ["PREVIOUS"] != "notarized")
    case "hdiutil":
        if args[0] == "create":
            Path(args[-1]).write_bytes(b"disk image")
        if args[0] == "attach":
            (Path(option("-mountpoint")) / "ALP.app/Contents").mkdir(parents=True)
    case "ditto":
        if "-c" in args:
            Path(args[-1]).write_bytes(b"zip")
        else:
            Path(args[-1]).mkdir(parents=True)
