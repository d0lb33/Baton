"""Message-local display labels. Addresses alone determine delivery."""


def _index(pairs):
    """Discard missing, address-only, unsafe and conflicting labels."""
    names = {}
    for address, label in pairs:
        if not isinstance(address, str) or not address.strip() or not isinstance(label, str):
            continue
        label = label.strip().replace("\xa0", " ")
        if not label or not label.isprintable() or any(c in label for c in "<>@"):
            continue
        key = address.casefold()
        if names.setdefault(key, label) != label:
            names[key] = None
    return names


def _select(addresses, names):
    return {address: name for address in addresses if (name := names.get(address.casefold()))}


def for_role(addresses, records):
    """Use only names and addresses found in the same Hx recipient record."""
    return _select(addresses, _index((r.get("address"), r.get("name")) for r in records))


def for_reply(message, groups):
    """Restrict labels to the final audience, including Cc promoted to To."""
    supplied = message.get("recipient_names", {})
    pairs = [(message.get("from"), message.get("from_name"))]
    for role in ("to", "cc", "reply_to"):
        pairs.extend(supplied.get(role, {}).items())
    names = _index(pairs)
    return {role: selected for role in ("to", "cc") if (selected := _select(groups[role], names))}
