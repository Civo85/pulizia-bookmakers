"""Test della modifica di config.toml dall'interfaccia."""
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

RADICE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RADICE))
import interfaccia  # noqa: E402
import modifica_config as mc  # noqa: E402

CONFIG = '''# Il mio config
[[account]]
email = "a@gmail.com"
password = "abcd efgh"   # password per le app

[bookmakers]
domini = [
  "fastbet.it",              #   132 mail  [IN LISTA] Fastbet <news@fastbet.it>
  "snai.it", "sisal.it",     # commento con ] parentesi
] # fine lista
altro = 1

[analisi]
account = "a@gmail.com"
'''


class TestModificaConfig(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.file = Path(self.dir.name) / "config.toml"
        self.file.write_text(CONFIG, encoding="utf-8")

    def tearDown(self):
        self.dir.cleanup()

    def leggi(self):
        return tomllib.loads(self.file.read_text(encoding="utf-8"))

    def test_sostituisce_solo_la_lista(self):
        mc.salva(self.file, "bookmakers", "domini", ["snai.it", "Star Casino", 'x"y'])
        d = self.leggi()
        self.assertEqual(d["bookmakers"]["domini"], ["snai.it", "Star Casino", 'x"y'])
        self.assertEqual(d["account"][0]["password"], "abcd efgh")
        self.assertEqual(d["bookmakers"]["altro"], 1)
        testo = self.file.read_text(encoding="utf-8")
        for commento in ("# Il mio config", "# password per le app", "# fine lista"):
            self.assertIn(commento, testo)
        self.assertEqual(Path(str(self.file) + ".bak").read_text(encoding="utf-8"), CONFIG)

    def test_aggiunge_chiave_e_sezione_mancanti(self):
        mc.salva(self.file, "analisi", "orari", ["13:00"])
        mc.salva(self.file, "filtro_promo", "parole_inutili", ["sondaggio"])
        d = self.leggi()
        self.assertEqual(d["analisi"], {"account": "a@gmail.com", "orari": ["13:00"]})
        self.assertEqual(d["filtro_promo"]["parole_inutili"], ["sondaggio"])

    def test_lista_lunga_su_piu_righe(self):
        parole = [f"parola{i}" for i in range(30)]
        mc.salva(self.file, "bookmakers", "domini", parole)
        self.assertEqual(self.leggi()["bookmakers"]["domini"], parole)

    def test_validazione(self):
        pv = interfaccia.pulisci_valori
        self.assertEqual(pv("domini", [" snai.it ", "SNAI.IT", "", "news@gmail.com"]),
                         ["snai.it", "news@gmail.com"])          # doppioni e vuoti tolti
        with self.assertRaises(ValueError):
            pv("domini", ["gmail.com"])                          # provider generico
        self.assertEqual(pv("orari", ["13:00", "8:05"]), ["08:05", "13:00"])
        for sbagliati in (["25:00"], ["mezzogiorno"], []):
            with self.assertRaises(ValueError):
                pv("orari", sbagliati)


if __name__ == "__main__":
    unittest.main()
