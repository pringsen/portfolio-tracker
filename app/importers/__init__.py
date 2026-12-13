"""Detect the broker from a CSV file's header and parse it."""
from app.importers import bitpanda, flatex, generic, trade_republic
from app.importers.base import ImportError_, ParsedTx, read_rows


def parse_file(text: str, default_broker: str = "Manual") -> tuple[str, list[ParsedTx]]:
    rows = read_rows(text, skip_until="Transaction ID") if "Transaction ID" in text[:5000] else read_rows(text)
    if not rows:
        raise ImportError_("The file is empty.")
    header = rows[0]
    if generic.matches(header):
        return "generic", generic.parse(rows, default_broker)
    if flatex.is_depot(header):
        return "flatex-depot", flatex.parse_depot(rows)
    if flatex.is_konto(header):
        return "flatex-konto", flatex.parse_konto(rows)
    if bitpanda.matches(header):
        return "bitpanda", bitpanda.parse(rows)
    if trade_republic.matches(header):
        return "trade-republic", trade_republic.parse(rows)
    raise ImportError_("Unknown file format. Header was: " + ", ".join(h.strip() for h in header[:8]))


__all__ = ["parse_file", "ParsedTx", "ImportError_"]
