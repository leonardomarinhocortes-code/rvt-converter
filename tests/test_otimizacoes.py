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

    def test_ultimo_bloco_25_bytes_m2(self):
        # gravado pelo Revit: 1 byte de dados, h = x^2 + x + 1, d = 65 (Partitions/273 de um projeto real)
        bloco = bytes.fromhex("ff000000000000c0fe01000000000080fd0300000000000003")
        self.assertTrue(rfa_io._final_ok(bloco))
        self.assertEqual(rfa_io._dados_do_final(bloco), bloco[:8])      # 65 bits antes da paridade
        self.assertFalse(rfa_io._final_ok(b"\xfe" + bloco[1:]))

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

    def test_validar_raiz_aceita_validos_e_rejeita_corrompidos(self):
        esq = catalogo.esquema_2023()
        num_eh = esq.por_nome["ElementHeader"].num
        g = converte.Gravador(esq, esq)
        g.out += struct.pack("<H", num_eh)
        g.objeto(None, num_eh, "ElementHeader")
        valido = bytes(g.out)

        self.assertEqual(objeto.validar_raiz(esq, valido), len(valido))
        with self.assertRaises(objeto.Erro):
            objeto.validar_raiz(esq, struct.pack("<H", 65000))
        with self.assertRaises(objeto.Erro):
            objeto.validar_raiz(esq, valido[:-3])

    def test_transcodificar_corpo_e_raiz_64_para_32_bits(self):
        import json
        with open(catalogo.JSON_2023, encoding="utf-8") as f:
            desc25 = json.load(f)
        def patch_cls(c):
            if c["nome"] in ("ElementId", "Identifier"):
                c["campos"] = [[nm + "64" if nm in ("m_id", "m_other") and tp["cod"] == "00000004" else nm,
                                {"cod": "0000000b"} if nm in ("m_id", "m_other") and tp["cod"] == "00000004" else tp]
                               for nm, tp in c["campos"]]
            for _, tp in c["campos"]:
                if isinstance(tp.get("ref"), dict):
                    patch_cls(tp["ref"]["def"])
            if isinstance(c.get("base"), dict):
                patch_cls(c["base"]["def"])

        for c in desc25["classes"]:
            patch_cls(c)
        e25 = esquema.ler(catalogo.montar(desc25))
        e23 = catalogo.esquema_2023()

        # ElementParents com filtro de elemento removido
        num_ep = e25.por_nome["ElementParents"].num
        buf = struct.pack("<HIqqqIIIIIIIB", num_ep, 3, 100, 999, 200, 0, 0, 0, 0, 0, 0, 0, 1)
        r = regras.Regras(); r.removidos = {999}
        esp = converte.Gravador(e25, e23, r).raiz(objeto.Leitor(e25, buf, adiado=True).raiz())
        av = {}
        obt, sem_cls = converte.transcodificar_corpo(e25, e23, buf, r, av)
        self.assertEqual(obt, esp)
        self.assertFalse(sem_cls)

        # Overflow de 32 bits emite o mesmo aviso do Gravador
        num_id = e25.por_nome["ElementId"].num
        buf_big = struct.pack("<Hq", num_id, 1 << 40)
        g_big = converte.Gravador(e25, e23, r)
        esp_big = g_big.raiz(objeto.Leitor(e25, buf_big, adiado=True).raiz())
        av_big = {}
        obt_big, _ = converte.transcodificar_corpo(e25, e23, buf_big, r, av_big)
        self.assertEqual(obt_big, esp_big)
        self.assertEqual(av_big, g_big.avisos)

    def test_campos_reordenados_usam_plano_rapido_com_bytes_do_ast(self):
        # 2024: GInfo grava m_categoryId primeiro (2023: m_tag, m_controlCommand, m_categoryId, m_flags)
        import json
        with open(catalogo.JSON_2023, encoding="utf-8") as f:
            desc = json.load(f)
        def acha(cs, nome):
            for c in cs:
                if c["nome"] == nome:
                    return c
                defs = [tp["ref"]["def"] for _, tp in c["campos"] if isinstance(tp.get("ref"), dict)]
                if isinstance(c.get("base"), dict):
                    defs.append(c["base"]["def"])
                r = acha(defs, nome)
                if r:
                    return r
        gi = acha(desc["classes"], "GInfo")
        gi["campos"] = [gi["campos"][2]] + gi["campos"][:2] + gi["campos"][3:]
        e24 = esquema.ler(catalogo.montar(desc))
        self.assertEqual([n for n, _ in e24.por_nome["GInfo"].campos][:3], ["m_categoryId", "m_tag", "m_controlCommand"])
        e23 = catalogo.esquema_2023()
        num = e24.por_nome["GInfo"].num
        plano = converte._compilar_transcodificador(e24, e23)[0].get(num)
        self.assertIsNotNone(plano)
        self.assertTrue(any(type(op) is tuple and op[0] == 18 for op in plano[1]))
        buf = struct.pack("<HiiiI", num, -2000123, 7, 9, 0x80000001)
        g = converte.Gravador(e24, e23)
        esp = g.raiz(objeto.Leitor(e24, buf, adiado=True).raiz())
        av = {}
        obt, sem_cls = converte.transcodificar_corpo(e24, e23, buf, None, av)
        self.assertEqual(obt, esp)
        self.assertEqual(obt[2:], struct.pack("<iiiI", 7, 9, -2000123, 0x80000001))
        self.assertFalse(sem_cls)
        self.assertEqual(av, g.avisos)

    def test_doc_no_pool_agrupa_por_classe_e_recusa_remocao_nova(self):
        class PoolFalso(object):
            def __init__(self, rem):
                self.rem = rem
            def map(self, fn, fatias):
                return [([(e, b"n" + c) for e, c in f[2]], set(), {"aviso": 1}, ["d"], 0, self.rem) for f in fatias]
        c = object.__new__(conversor.Conversao)
        c.trabalhadores = 2; c.avisos = {}
        brutos = {7: [(1, b"a"), (2, b"b")], 101: [(1, b"h"), (3, b"x")]}
        r = regras.Regras()
        med = conversor.Medidor(1, 0, 0, "")
        novos = c._doc_no_pool(PoolFalso(set()), brutos, {3}, r, med)
        self.assertEqual(list(novos.items()), [(7, [(1, b"na"), (2, b"nb")]), (101, [(1, b"nh")])])
        self.assertEqual(c.avisos, {"aviso": 2})
        self.assertEqual(r.desconhecidos, {"d"})
        self.assertIsNone(c._doc_no_pool(PoolFalso({99}), brutos, {3}, r, med))

    def test_particao_fallback_sequencial_e_limiar_doc_pequeno(self):
        import particao
        esq = catalogo.esquema_2023()
        num_ep = esq.por_nome["ElementParents"].num
        marc = particao.Item("marcador", nome="ContentMarker",
                             arv=("raiz", 0, ("obj", 0, [("m_oContentKey", ("nulo",))])))

        def fazer_itens(n):
            regs = [(i + 1, struct.pack("<HIiIIIIIIIB", num_ep, 1, 999, 0, 0, 0, 0, 0, 0, 0, 1)) for i in range(n)]
            dados = particao.monta_blocos(regs, 102, 4)[0][2]
            return [marc,
                    particao.Item("marcador", nome="SegmentMarker", campos=(4, n, 0, len(dados))),
                    particao.Item("bloco", classe=102, dados=dados)]

        class PoolEspiao(object):
            def __init__(self):
                self.chamadas = 0
            def map(self, fn, fatias):
                self.chamadas += 1
                return [([(e, c) for e, c in f[2]], set(), {}, [], 0, {999}) for f in fatias]

        def nova_conv():
            c = object.__new__(conversor.Conversao)
            c.ea = esq; c.eb = esq; c.trabalhadores = 2; c.limiar_paralelo = 4
            c.avisos = {}; c.docs = [regras.Regras()]; c.chaves = []
            c.medidor = conversor.Medidor(1, 0, 0, "")
            return c

        # Documento pequeno (< 256 registros e < 256 KiB): nao vai para o pool
        pool_peq = PoolEspiao()
        saida_peq = nova_conv()._particao(fazer_itens(10), 4, pool=pool_peq)
        self.assertEqual(pool_peq.chamadas, 0)
        self.assertEqual(len(saida_peq[0]["tipos"][102]), 10)

        # Documento grande (>= 256 registros) com remocao nova no worker: cai em sequencia sem 2a chamada ao pool
        pool_grd = PoolEspiao()
        saida_grd = nova_conv()._particao(fazer_itens(260), 4, pool=pool_grd)
        self.assertEqual(pool_grd.chamadas, 1)
        self.assertEqual(len(saida_grd[0]["tipos"][102]), 260)

    def test_objeto_sintetico_nao_corrompe_cache_de_nomes(self):
        e_quente = esquema.ler(catalogo.catalogo_2023())
        e_limpo = esquema.ler(catalogo.catalogo_2023())
        num_par = e_quente.por_nome["std::pair< ElementId, int >"].num
        num_item = e_quente.por_nome["ParamBindingTrackingItem"].num
        num_id = e_quente.por_nome["ElementId"].num
        num_ident = e_quente.por_nome["Identifier"].num

        def el_id(val):
            return ("obj", num_id, [("m_id", ("obj", num_ident, [("m_id", struct.pack("<i", val))]))])

        # Aquece nomes_por_cls e _rapido_1niv com o par padrao (first, second)
        par_padrao = ("obj", num_par, [("first", el_id(1)), ("second", struct.pack("<i", 2))])
        g_quente = converte.Gravador(e_quente, e_quente)
        g_quente.objeto(par_padrao, num_par, "")
        g_quente.objeto(par_padrao, num_item, "")

        # Agora grava um objeto sintetico reutilizando num_par com os campos de ParamBindingTrackingItem
        sintetico = ("obj", num_par, [
            ("m_categoryId", el_id(-2000011)),
            ("m_bindingIds", ("vet", [el_id(42)])),
        ])
        g_sint = converte.Gravador(e_quente, e_quente)
        g_sint.objeto(sintetico, num_item, "")
        g_ref = converte.Gravador(e_limpo, e_limpo)
        g_ref.objeto(sintetico, num_item, "")
        self.assertEqual(bytes(g_sint.out), bytes(g_ref.out))
        self.assertEqual(bytes(g_sint.out), struct.pack("<iIi", -2000011, 1, 42))

    def test_cache_catalogo_2023_ignora_arquivo_truncado(self):
        cache_ant = dict(catalogo._CACHE)
        arq_ant = catalogo.CACHE_BIN_2023
        try:
            with tempfile.TemporaryDirectory() as tmp:
                arq = os.path.join(tmp, ".catalogo_2023.bin")
                catalogo.CACHE_BIN_2023 = arq
                catalogo._CACHE.clear()
                gz1 = catalogo.catalogo_2023_gz()
                raw1 = catalogo.catalogo_2023()
                with open(arq, "rb") as f:
                    blob = f.read()
                self.assertTrue(blob.startswith(b"RC23"))
                # Trunca o arquivo em disco e forca recarregamento
                with open(arq, "wb") as f:
                    f.write(blob[:-100])
                catalogo._CACHE.clear()
                gz2 = catalogo.catalogo_2023_gz()
                raw2 = catalogo.catalogo_2023()
                descomp, usados = rfa_io.gunzip_em(gz2, 0)
                self.assertEqual(usados, len(gz2))
                self.assertEqual(descomp, raw2)
                self.assertEqual(gz2, gz1)
                self.assertEqual(raw2, raw1)
        finally:
            catalogo.CACHE_BIN_2023 = arq_ant
            catalogo._CACHE.clear()
            catalogo._CACHE.update(cache_ant)

    def test_campo_descartado_com_classe_recursiva_nao_estoura_pilha(self):
        # 2026+: campo so da origem que e lista de objetos embutidos de uma classe que contem a si mesma (arvore)
        import json
        with open(catalogo.JSON_2023, encoding="utf-8") as f:
            desc = json.load(f)
        no = {"nome": "NoArvore2026", "base": 0, "ver": 1, "guids": [],
              "campos": [["m_filhos", {"cod": "0000500e", "ref": 0}]]}
        desc["classes"].append(no)
        # o numero da classe conta tambem as classes embutidas em outras: le do catalogo montado
        num_no = esquema.ler(catalogo.montar(desc)).por_nome["NoArvore2026"].num
        no["campos"][0][1]["ref"] = num_no
        def acha(cs, nome):
            for c in cs:
                if c["nome"] == nome:
                    return c
                defs = [tp["ref"]["def"] for _, tp in c["campos"] if isinstance(tp.get("ref"), dict)]
                if isinstance(c.get("base"), dict):
                    defs.append(c["base"]["def"])
                r = acha(defs, nome)
                if r:
                    return r
        acha(desc["classes"], "Identifier")["campos"].append(["m_arvore2026", {"cod": "0000500e", "ref": num_no}])
        e26 = esquema.ler(catalogo.montar(desc))
        self.assertEqual(len(e26.por_nome["Identifier"].campos), 2)
        e23 = catalogo.esquema_2023()

        num_id = e26.por_nome["Identifier"].num
        buf = struct.pack("<HiI", num_id, 7, 0)     # m_id = 7, m_arvore2026 = lista vazia
        g = converte.Gravador(e26, e23)
        esp = g.raiz(objeto.Leitor(e26, buf, adiado=True).raiz())
        av = {}
        obt, _ = converte.transcodificar_corpo(e26, e23, buf, None, av)
        self.assertEqual(obt, esp)
        self.assertEqual(av, g.avisos)

    def test_script_sem_guard_main_seguro_no_windows(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            arq = os.path.join(tmp, "sem_main.py")
            with open(arq, "w", encoding="utf-8") as f:
                f.write("import sys\nsys.path.insert(0, %r)\nimport conversor\n"
                        "print('SAFE', conversor._pode_usar_multiprocessos())\n" % RAIZ)
            p = subprocess.run([sys.executable, arq], capture_output=True, text=True, timeout=10)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("SAFE False", p.stdout)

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
