# -*- coding: utf-8 -*-
"""Testes das otimizacoes de performance e paridade binaria (roda com `python -m unittest` ou `pytest`)."""
import os, random, struct, sys, tempfile, unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

import catalogo, comparar, conversor, converte, esquema, lote, objeto, regras, rfa_io


def _codigo_referencia_polinomial(bloco):
    """Divisao polinomial direta original por x^2805 + x^510 + 1 em GF(2)."""
    grau = 2805
    mask = (1 << grau) - 1
    a = int.from_bytes(bloco.translate(rfa_io._REV), "big") << (grau + 12)
    while a.bit_length() > grau:
        alto = a >> grau
        a = (a & mask) ^ alto ^ (alto << 510)
    p = int(format(a, "0%db" % grau)[::-1], 2)
    return (p << 12).to_bytes(353, "little")


class TesteOtimizacoesCirurgicas(unittest.TestCase):
    def test_gf2_frobenius_igual_divisao_polinomial(self):
        rng = random.Random(20261215)
        for bloco in (
            bytes(rfa_io.UTIL),
            b"\xff" * rfa_io.UTIL,
            b"\x01" + bytes(rfa_io.UTIL - 1),
            bytes(rfa_io.UTIL - 1) + b"\x80",
            rng.randbytes(rfa_io.UTIL),
        ):
            self.assertEqual(rfa_io.codigo(bloco), _codigo_referencia_polinomial(bloco))

    def test_conferir_e_tirar_codigos_unico_passe(self):
        rng = random.Random(42)
        for tam in (1, 82, 500, 5170, 64895, 64896, 64897, 140000):
            dados = rng.randbytes(tam)
            bruto = rfa_io.por_codigos(dados)
            limpo, n_bl, ruins = rfa_io.conferir_e_tirar_codigos(bruto)
            self.assertEqual(ruins, 0)
            self.assertGreaterEqual(n_bl, 1)
            self.assertEqual(limpo, rfa_io.tirar_codigos(bruto))
            self.assertEqual(limpo[:tam], dados)

            mut = bytearray(bruto)
            mut[0] ^= 0x01
            self.assertGreaterEqual(rfa_io.conferir_e_tirar_codigos(bytes(mut))[2], 1)
            mut2 = bytearray(bruto)
            mut2[-1] ^= 0x80
            self.assertGreaterEqual(rfa_io.conferir_e_tirar_codigos(bytes(mut2))[2], 1)

    def test_cache_catalogo_2023_em_memoria(self):
        raw = catalogo.catalogo_2023()
        esq = catalogo.esquema_2023()
        gz = catalogo.catalogo_2023_gz()
        self.assertIn("ElementHeader", esq.por_nome)
        descomp, usados = rfa_io.gunzip_em(gz, 0)
        self.assertEqual(usados, len(gz))
        self.assertEqual(descomp, raw)

    def test_leitor_menor_m_e_gravador_rapido_1niv(self):
        esq = catalogo.esquema_2023()
        num_eh = esq.por_nome["ElementHeader"].num
        g0 = converte.Gravador(esq, esq)
        g0.out += struct.pack("<H", num_eh)
        g0.objeto(None, num_eh, "ElementHeader")
        buf = bytes(g0.out)

        L = objeto.Leitor(esq, buf, adiado=True)
        arv = L.raiz()
        self.assertEqual(L.menor_m, converte.Gravador._menor_numero(arv[2]))

        g1 = converte.Gravador(esq, esq)
        out1 = g1.raiz(arv)
        g2 = converte.Gravador(esq, esq)
        out2 = g2.raiz(arv, L.menor_m)
        self.assertEqual(out1, buf)
        self.assertEqual(out2, buf)

    def test_planos_isolados_entre_catalogos_diferentes_no_mesmo_processo(self):
        # Garante que converter dois arquivos de versoes diferentes no mesmo processo nao reutiliza plano errado
        import json
        with open(catalogo.JSON_2023, encoding="utf-8") as f:
            desc24 = json.load(f)
        for c in desc24["classes"]:
            if c["nome"] == "Identifier":
                c["campos"] = [["m_id", {"cod": "0000000b"}]]   # mesmo nome de campo, mas 8 bytes (int64)
        e23 = catalogo.esquema_2023()
        e24 = esquema.ler(catalogo.montar(desc24))

        # 1o arquivo: 2023 -> 2023 (4 bytes -> 4 bytes)
        num23 = e23.por_nome["Identifier"].num
        b23 = struct.pack("<Hi", num23, 123)
        L23 = objeto.Leitor(e23, b23, adiado=True)
        self.assertEqual(converte.Gravador(e23, e23).raiz(L23.raiz()), b23)

        # 2o arquivo no mesmo processo: 2024 -> 2023 (8 bytes -> 4 bytes)
        num24 = e24.por_nome["Identifier"].num
        b24 = struct.pack("<Hq", num24, 456)
        L24 = objeto.Leitor(e24, b24, adiado=True)
        self.assertEqual(converte.Gravador(e24, e23).raiz(L24.raiz()), struct.pack("<Hi", num23, 456))

    def test_amostras_locais_se_definidas(self):
        pasta = os.environ.get("RVT_AMOSTRAS")
        if not pasta or not os.path.isdir(pasta):
            self.skipTest("defina RVT_AMOSTRAS para validar paridade em arquivos .rfa/.rvt reais")
        import pythoncom
        pythoncom.CoInitialize()
        for nome in ("sample_2025.rfa", "sample_2025.rvt"):
            ent = os.path.join(pasta, nome)
            ref = ent + "_ref_out" + os.path.splitext(nome)[1]
            if not (os.path.isfile(ent) and os.path.isfile(ref)):
                continue
            with tempfile.TemporaryDirectory() as tmp:
                sai = os.path.join(tmp, "out" + os.path.splitext(nome)[1])
                conversor.converter_arquivo(ent, sai)
                self.assertEqual(lote.verificar(sai), [])
                self.assertTrue(comparar.comparar(sai, ref))


if __name__ == "__main__":
    unittest.main()
