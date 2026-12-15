"""Check the repository Hx operation tables without opening a mailbox."""
from pathlib import Path
import re

from exchange_mail.hx_channel import _FAMILIES
from exchange_mail.hx_client import TOOL_OPERATIONS
from hx_live import COMMANDS


MAP = Path(__file__).resolve().parents[1] / "capture" / "PROTOCOL.md"
ROW = re.compile(r"^\|\s*`(\d+\.\d+)`\s*\|\s*(\d+)\s*\|", re.MULTILINE)


def check(markdown):
    implemented, separator, remainder = markdown.partition("### Provider entries without a public operation")
    if not separator:
        return ["Missing provider-only section in capture/PROTOCOL.md"]
    errors = []
    documented = {}
    active = set()
    for section, exposed in ((implemented, True), (remainder, False)):
        for root, command in ROW.findall(section):
            if root in documented:
                errors.append(f"{root} appears more than once in the map")
            documented[root] = int(command)
            if exposed:
                active.add(root)
    for root in sorted(COMMANDS.keys() | documented.keys()):
        if COMMANDS.get(root) != documented.get(root):
            errors.append(f"{root} provider={COMMANDS.get(root)} map={documented.get(root)}")

    # Submission is gated separately in HxChannel. Initialization and
    # BeginSync belong to the provider. Incoming frames have no command.
    one_shot = set(_FAMILIES) | {"1.62"}
    expected = one_shot | {"224.59", "0.44"}
    for root in sorted(expected - active):
        errors.append(f"{root} needs an implemented operation row")
    for root in sorted(active - expected):
        errors.append(f"{root} has no known route. Check the provider-only table.")
    for tool, roots in TOOL_OPERATIONS.items():
        for root in sorted(set(roots) - one_shot):
            errors.append(f"{tool} requires {root} without a single-reply channel route")
    return errors


if __name__ == "__main__":
    issues = check(MAP.read_text(encoding="utf-8"))
    if issues:
        raise SystemExit("\n".join(issues))
    print(f"Hx map matches {len(COMMANDS)} provider commands and {len(TOOL_OPERATIONS)} tool requirements.")
