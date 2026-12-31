"""Neutrale Vergleichsregel für bereits gelesene JSON-Werte."""


def json_values_equal(a: object, b: object) -> bool:
    """Vergleicht JSON-Werte rekursiv. Objektschlüssel sind ungeordnet,
    Listen geordnet und boolesche Werte von Zahlen verschieden.
    """
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(json_values_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(json_values_equal(x, y) for x, y in zip(a, b))
    return a == b
