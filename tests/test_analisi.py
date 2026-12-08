"""Test dell'analisi promo: riconoscimento scadenze e riepilogo, con Gmail/SMTP simulati."""
import datetime as dt
import imaplib
import smtplib
import sys
import unittest
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

RADICE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RADICE))
import analisi  # noqa: E402
import pulizia  # noqa: E402

LUNEDI = dt.date(2026, 12, 7)


class TestScadenze(unittest.TestCase):
    CASI = {
        "Bonus valido fino al 15/12": dt.date(2026, 12, 15),
        "Promo dal 1/12 al 20/12/2026": dt.date(2026, 12, 20),
        "Offerta valida fino al 31 dicembre": dt.date(2026, 12, 31),
        "Scade il 10 dic. 2026, gioca ora": dt.date(2026, 12, 10),
        "Solo oggi: raddoppiamo la ricarica": LUNEDI,
        "Hai ancora 48 ore per la freebet": dt.date(2026, 12, 9),
        "Ultime 24 ore!": dt.date(2026, 12, 8),
        "Entro domenica ricarica e ricevi": dt.date(2026, 12, 13),
        "Bonus valido fino al 5/1": dt.date(2027, 1, 5),
        "Solo questo weekend cashback 20%": dt.date(2026, 12, 13),
        "Scade domani il tuo bonus": dt.date(2026, 12, 8),
        "Ricarica entro le 23:59 del 9/12": dt.date(2026, 12, 9),
        "Valida fino al 15/12, ma solo oggi raddoppio": LUNEDI,
        # niente scadenza: importi, quote, durate generiche
        "Quota maggiorata fino a quota 2.50": None,
        "Bonus fino a 100€ sul primo deposito": None,
        "Ricevi il 50% fino a 1.000€": None,
        "Il bonus va giocato entro 30 giorni": None,
    }

    def test_casi(self):
        for testo, atteso in self.CASI.items():
            with self.subTest(testo=testo):
                self.assertEqual(analisi.trova_scadenza(testo, LUNEDI), atteso)


class TestAnalisiCompleta(unittest.TestCase):
    """Oggi martedì 8/12/2026: la settimana è lunedì 7 – domenica 13."""

    OGGI = dt.date(2026, 12, 8)

    def test_settimana(self):
        self.assertEqual(analisi.settimana(self.OGGI), (dt.date(2026, 12, 7), dt.date(2026, 12, 13)))
        self.assertEqual(analisi.settimana(dt.date(2026, 12, 13))[0], dt.date(2026, 12, 7))

    def test_riepilogo_settimanale(self):
        def mail(da, oggetto, corpo, giorno):
            m = EmailMessage()
            m["From"], m["Subject"] = da, oggetto
            m["Date"] = format_datetime(dt.datetime(2026, 12, giorno, 12, 0).astimezone())
            m.set_content("testo")
            m.add_alternative(f"<html><head><style>p{{}}</style></head><body>{corpo}</body></html>",
                              subtype="html")
            return m.as_bytes()

        posta = [
            # questa settimana
            mail("SNAI <p@snai.it>", "Ricarica e ricevi bonus", "<p>Approfittane!</p>", 7),
            mail("Fastbet <n@fastbet.it>", "Solo per te", "<p>Freebet da 5&euro;! Solo oggi.</p>", 8),
            mail("Sisal <x@sisal.it>", "Bonus sul deposito", "<p>Valida fino a domani</p>", 7),
            mail("Netwin <a@netwin.it>", "Classifica: in palio bonus", "<p>Scade domenica</p>", 7),
            # settimana scorsa
            mail("Sisal <x@sisal.it>", "Cashback 20%", "<p>Valido fino al 15/12</p>", 2),
            mail("SNAI <p@snai.it>", "Giri gratis sulle slot", "<p>Divertiti</p>", 2),
            mail("Sisal <x@sisal.it>", "Raddoppiamo la ricarica", "<p>Fino al 06/12</p>", 4),
        ]

        class Gmail:
            query = None
            def __init__(self, host): pass
            def login(self, u, p): pass
            def logout(self): pass
            def list(self): return "OK", [b'(\\All) "/" "[Gmail]/Tutti i messaggi"']

            def select(self, f, readonly):
                assert readonly, "l'analisi deve essere in sola lettura"
                return "OK", [b"1"]

            def uid(self, cmd, *a):
                assert cmd in ("SEARCH", "FETCH")
                if cmd == "SEARCH":
                    Gmail.query = self.literal.decode()
                    return "OK", [" ".join(map(str, range(len(posta)))).encode()]
                return "OK", [(f"{u} (X-GM-MSGID {900 + int(u)} UID {u} BODY[] {{1}}".encode(),
                               posta[int(u)]) for u in a[0].split(",")]

        inviate = []

        class Smtp:
            def __init__(self, *a, **k): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def login(self, u, p): pass
            def send_message(self, m): inviate.append(m)

        imaplib.IMAP4_SSL, smtplib.SMTP_SSL = Gmail, Smtp
        cfg = pulizia.carica_config(RADICE / "config.example.toml")
        cfg["analisi"]["account"] = cfg["account"][0]["email"]
        self.assertTrue(analisi.esegui_analisi(cfg, invia_mail=True, oggi=self.OGGI))

        # cerca indietro di giorni_recenti (30) per le promo a cavallo di settimana
        trenta_giorni_fa = dt.datetime.combine(self.OGGI - dt.timedelta(days=30), dt.time())
        self.assertIn(f"after:{int(trenta_giorni_fa.timestamp())}", Gmail.query)

        self.assertEqual(len(inviate), 1)
        self.assertIn("2 in scadenza, 2 altre buone", inviate[0]["Subject"])
        corpo = inviate[0].get_body(("plain",)).get_content()
        self.assertIn("Promo della settimana 07/12 – 13/12", corpo)
        in_scadenza, altre = corpo.split("ALTRE PROMO BUONE")
        self.assertIn("SCADE OGGI (mar 08/12) — Fastbet: Solo per te", in_scadenza)  # dal testo
        self.assertIn("Sisal: Bonus sul deposito", in_scadenza)                     # "fino a domani"
        self.assertIn("Ricarica e ricevi bonus  [scade dom 13/12, fine settimana", altre)
        self.assertIn("Cashback 20%  [scade mar 15/12", altre)   # settimana scorsa, a cavallo
        self.assertNotIn("Giri gratis", corpo)      # settimana scorsa senza scadenza scritta
        self.assertNotIn("Raddoppiamo", corpo)      # già scaduta
        self.assertNotIn("Classifica", corpo)       # promo inutile
        self.assertIn("#all/385", corpo)            # link a Gmail (901 in esadecimale)


class TestPerche(unittest.TestCase):
    def test_spiegazione(self):
        import contextlib
        import io

        def mail(da, oggetto, corpo, giorno):
            m = EmailMessage()
            m["From"], m["Subject"] = da, oggetto
            m["Date"] = format_datetime(dt.datetime(2026, 12, giorno, 9, 0).astimezone())
            m.set_content(corpo)
            return m.as_bytes()

        posta = [
            mail("Domusbet <promo@news.domusbet.it>", "200% di bonus ricarica per te",
                 "Ricarica ora: offerta valida solo oggi. Regolamento valido fino al 31/12/2026.", 7),
            mail("Pippobet <info@pippobet.com>", "Bonus del 50%", "Approfittane", 7),
        ]

        class Gmail:
            def __init__(self, host): pass
            def login(self, u, p): pass
            def logout(self): pass
            def list(self): return "OK", [b'(\\All) "/" "[Gmail]/Tutti i messaggi"']
            def select(self, f, readonly): assert readonly; return "OK", [b"1"]

            def uid(self, cmd, *a):
                assert cmd in ("SEARCH", "FETCH")
                if cmd == "SEARCH":
                    return "OK", [b"0 1"]
                return "OK", [(f"{u} (UID {u} BODY[] {{1}}".encode(), posta[int(u)])
                              for u in a[0].split(",")]

        imaplib.IMAP4_SSL = Gmail
        cfg = pulizia.carica_config(RADICE / "config.example.toml")
        cfg["analisi"]["account"] = cfg["account"][0]["email"]
        uscita = io.StringIO()
        with contextlib.redirect_stdout(uscita):
            self.assertTrue(analisi.spiega(cfg, "bonus", oggi=dt.date(2026, 12, 8)))
        testo = uscita.getvalue()
        self.assertIn("Mittente in lista (domusbet.it)", testo)
        self.assertIn("l'oggetto contiene 'ricarica', 'bonus'", testo)
        self.assertIn('dalla frase: "valida solo oggi"', testo)
        self.assertIn("ESCLUSA: già scaduta (07/12)", testo)
        self.assertIn('aggiungi "pippobet.com" in Pulizia', testo)


if __name__ == "__main__":
    unittest.main()
