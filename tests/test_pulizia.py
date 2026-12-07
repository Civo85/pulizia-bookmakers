"""Test con un server Gmail simulato: nessuna connessione reale.

Esecuzione:  python3 -m unittest discover tests
"""
import imaplib
import sys
import unittest
from pathlib import Path

RADICE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RADICE))
import pulizia  # noqa: E402

CFG = pulizia.carica_config(RADICE / "config.example.toml")
CARTELLE = [b'(\\All) "/" "[Gmail]/Tutti i messaggi"', b'(\\Trash) "/" "[Gmail]/Cestino"']


class GmailFinto:
    """Simula imaplib.IMAP4_SSL con un elenco di (mittente, oggetto)."""

    def __init__(self, mail, move_ko=False):
        self.mail = {str(i): m for i, m in enumerate(mail, 1)}
        self.move_ko = move_ko
        self.cestino, self.etichettate, self.query, self.ro = [], [], None, None

    def __call__(self, host):
        return self

    def login(self, u, p): pass
    def logout(self): pass
    def list(self): return "OK", CARTELLE
    def create(self, n): return "NO", [b"exists"]
    def expunge(self): return "OK", []

    def select(self, f, readonly):
        self.ro = readonly
        return "OK", [b"1"]

    def uid(self, cmd, *a):
        if cmd == "SEARCH":
            self.query = getattr(self, "literal", b"").decode()
            return "OK", [" ".join(self.mail).encode()]
        if cmd == "FETCH":
            out = []
            for u in a[0].split(","):
                da, ogg = self.mail[u]
                out.append((f"{u} (UID {u} BODY {{1}}".encode(),
                            f"From: {da}\r\nSubject: {ogg}\r\nDate: Mon, 1 Sep 2026\r\n\r\n".encode()))
            return "OK", out
        assert not self.ro, "scrittura in modalità sola lettura"
        ids = a[0].split(",")
        if cmd == "MOVE":
            if self.move_ko:
                return "NO", [b"System Error (Failure)"]
            self.cestino += ids
        elif cmd == "COPY":
            (self.cestino if "Cestino" in a[1] else self.etichettate).extend(ids)
        return "OK", []


class TestPulizia(unittest.TestCase):
    def esegui(self, finto, account, esegui=True):
        imaplib.IMAP4_SSL = finto
        return pulizia.elabora_account(account, CFG, esegui, False)

    def test_anteprima_non_tocca_nulla(self):
        g = GmailFinto([("x@snai.it", "Bonus")])
        self.esegui(g, {"email": "a@gmail.com", "password": "x"}, esegui=False)
        self.assertTrue(g.ro)
        self.assertEqual(g.cestino, [])

    def test_pulizia_rispetta_iscrizione(self):
        g = GmailFinto([("x@snai.it", "Quota maggiorata"), ("x@snai.it", "Conferma registrazione")])
        n = self.esegui(g, {"email": "a@gmail.com", "password": "x"})
        self.assertEqual(n, 1)
        self.assertEqual(g.cestino, ["1"])
        self.assertIn("older_than:2m", g.query)
        self.assertIn("-has:attachment", g.query)

    def test_ripiego_se_gmail_rifiuta_move(self):
        g = GmailFinto([("x@snai.it", "Promo")] * 120, move_ko=True)
        self.assertEqual(self.esegui(g, {"email": "a@gmail.com", "password": "x"}), 120)

    def test_filtro_promo(self):
        g = GmailFinto([
            ("x@snai.it", "Ricarica 20 e ricevi 10 di bonus"),
            ("x@snai.it", "Scopri i nostri giochi"),
            ("x@snai.it", "Classifica settimanale: in palio un bonus"),
            ("x@snai.it", "Il weekend di calcio ti aspetta"),
            ("x@snai.it", "Conferma il tuo indirizzo"),
        ])
        self.esegui(g, {"email": "b@gmail.com", "password": "x", "filtro_promo": True})
        self.assertEqual(g.etichettate, ["1"])
        self.assertEqual(sorted(g.cestino), ["2", "3"])
        self.assertNotIn("older_than", g.query)

    def test_mittenti_con_spazi_tra_virgolette(self):
        cfg = {**CFG, "bookmakers": {"domini": ["snai.it", "Star Casino"]}}
        self.assertIn('from:"Star Casino"', pulizia.costruisci_query(cfg))


class TestInterfaccia(unittest.TestCase):
    def test_avanzamento_sovrascrive_la_riga(self):
        import interfaccia
        lavoro = interfaccia.Lavoro()
        u = interfaccia.Uscita(lavoro)
        for s in ["  5 mail\n", "  ...200/500", "\r", "  ...500/500", "\r", "\n", "fine\n"]:
            u.write(s)
        self.assertEqual(lavoro.testo, "  5 mail\n  ...500/500\nfine\n")


class TestServizio(unittest.TestCase):
    def test_orari_e_recupero(self):
        import datetime as dt
        import servizio
        orari = [dt.time(8, 0)]
        giorno = dt.date(2026, 12, 7)
        alle = lambda h, m=0: dt.datetime.combine(giorno, dt.time(h, m))  # noqa: E731
        self.assertIsNone(servizio.da_eseguire(alle(7, 59), orari, {}))
        self.assertEqual(servizio.da_eseguire(alle(8), orari, {}), "2026-12-07 08:00")
        self.assertEqual(servizio.da_eseguire(alle(15), orari, {}), "2026-12-07 08:00")  # recupero
        self.assertIsNone(servizio.da_eseguire(alle(21), orari, {}))                     # troppo tardi
        fatto = {"eseguite": ["2026-12-07 08:00"]}
        self.assertIsNone(servizio.da_eseguire(alle(9), orari, fatto))                   # niente doppioni


if __name__ == "__main__":
    unittest.main()
