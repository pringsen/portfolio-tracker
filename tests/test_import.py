import os
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp()

from fastapi.testclient import TestClient  # noqa: E402

from app.importers import parse_file  # noqa: E402
from app.main import app  # noqa: E402

FLATEX_DEPOT = """Buchungstag;Valuta;Bezeichnung;ISIN;Nominal (Stk.);;Betrag;;Kurs;;Devisenkurs;TA.-Nr.;Buchungsinformation
08.02.2024;12.02.2024;ISHARES S&P 500 EUR HEDGED ETF;IE00B3ZW0K18;28;Stück;2944.98;€;105.18;€;1.00;3600792030;Ausführung ORDER Kauf IE00B3ZW0K18 208279596
"""
FLATEX_KONTO = """Buchungstag;Valuta;Empfänger;Zahlungspfl.;TA.Nr.;Buchungsinformationen;Betrag;
08.02.2024;08.02.2024;Someone;AT00;3600267404;;3000.00;€
08.02.2024;12.02.2024;;;3600792034;Ausführung ORDER Kauf IE00B3ZW0K18 208279596;-2947.49;€
"""
GENERIC = """Date,Asset,Platform,Type,Quantity,Fee,Fee Currency,Price,Price Currency,FX Rate,Value EUR,Comment,PositionChange
"19.10.2026 07:56:40",BTC,Bitpanda,swap,"0,0136",0,BTC,"73730,9441",EUR,"1,000000","1.001,25 €",abc-1,"0,01358"
"19.10.2026 07:56:40",EURC,Bitpanda,swap,"1002,5000",0,EURC,"0,9988",EUR,"1,000000","1.001,25 €",abc-2,"-1002,50000"
01.01.2014,EUR,Fixed Asset,deposit,"50000,00000",,,"1,0000",EUR,"1,000000","50.000,00 €",,50000
"""


def test_detects_flatex_depot():
    fmt, txs = parse_file(FLATEX_DEPOT)
    assert fmt == "flatex-depot"
    assert txs[0].type == "BUY" and txs[0].quantity == 28 and txs[0].amount_eur == -2944.98


def test_flatex_konto_skips_orders():
    fmt, txs = parse_file(FLATEX_KONTO)
    assert fmt == "flatex-konto" and len(txs) == 1 and txs[0].type == "DEPOSIT"


def test_generic_sheet_format():
    fmt, txs = parse_file(GENERIC)
    assert fmt == "generic"
    btc, eurc, dep = txs
    assert btc.type == "BUY" and abs(btc.quantity - 0.01358) < 1e-9 and btc.amount_eur == -1001.25
    assert eurc.type == "SELL" and eurc.asset_class == "CASH"
    assert dep.type == "DEPOSIT" and dep.amount_eur == 50000


def test_import_endpoint_dedupes():
    with TestClient(app) as c:
        r1 = c.post("/api/import", files={"file": ("d.csv", FLATEX_DEPOT.encode())}).json()
        r2 = c.post("/api/import", files={"file": ("d.csv", FLATEX_DEPOT.encode())}).json()
        assert (r1["added"], r2["added"], r2["duplicates"]) == (1, 0, 1)
        h = c.get("/api/holdings").json()
        assert h[0]["symbol"] == "IE00B3ZW0K18" and h[0]["quantity"] == 28
        assert c.get("/api/freedom").status_code == 200
        assert c.get("/api/report/2024").status_code == 200
        assert c.get("/").status_code == 200
