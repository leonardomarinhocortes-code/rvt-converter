# -*- coding: utf-8 -*-
"""Ponto de entrada do .exe: arraste famílias (.rfa), projetos (.rvt) ou pastas sobre ele.

Cada arquivo de 2024 a 2027 vira <nome>_R2023.rfa/.rvt ao lado do original (o original não é alterado).

Uso:  Conversor2023.exe <arquivos ou pastas...> [--saida PASTA] [--sem-pausa]
      python app.py     <arquivos ou pastas...> [--saida PASTA] [--sem-pausa]
"""
import os, sys, time, traceback

VERSAO = "0.1.0"
EXTENSOES = (".rfa", ".rvt")
SUFIXO = "_R2023"

if getattr(sys, "frozen", False):
    sys.path.insert(0, getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)))
else:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def juntar_arquivos(caminhos):
    """Arquivos .rfa/.rvt dos caminhos, sem repetir. Pastas: só o primeiro nível e sem os _R2023 (já convertidos);
    arquivo dado direto entra sempre (se for 2023, a conversão explica por que recusa)."""
    vistos, out = set(), []
    for c in caminhos:
        c = os.path.abspath(c)
        pasta = os.path.isdir(c)
        filhos = sorted(os.path.join(c, n) for n in os.listdir(c)) if pasta else [c]
        for f in filhos:
            base, ext = os.path.splitext(os.path.basename(f))
            if (os.path.isfile(f) and ext.lower() in EXTENSOES and not (pasta and base.endswith(SUFIXO))
                    and f.lower() not in vistos):
                vistos.add(f.lower())
                out.append(f)
    return out


def destino_de(entrada, pasta_saida=None):
    base, ext = os.path.splitext(os.path.basename(entrada))
    return os.path.join(pasta_saida or os.path.dirname(entrada), base + SUFIXO + ext.lower())


class Barra(object):
    """Barra de progresso numa linha do console, redesenhada no lugar (só quando a saída é um console)."""
    LARGURA = 24
    PARTE_CONVERSAO = 0.8           # o resto é a conferência (releitura do arquivo gravado)

    def __init__(self, nome=""):
        self.nome = nome
        self.ativa = bool(sys.stdout) and sys.stdout.isatty()
        self.t0 = time.time(); self.ultima = 0.0; self.tam = 0

    def conversao(self, fracao, etapa):
        self.mostra(fracao * self.PARTE_CONVERSAO, etapa)

    def conferencia(self, fracao):
        self.mostra(self.PARTE_CONVERSAO + fracao * (1 - self.PARTE_CONVERSAO), "conferindo")

    def mostra(self, fracao, etapa):
        if not self.ativa:
            return
        agora = time.time()
        if agora - self.ultima < 0.25:
            return
        self.ultima = agora
        titulo("%d%% - %s - Conversor 2023" % (int(fracao * 100), self.nome))
        cheio = int(fracao * self.LARGURA)
        decorrido = agora - self.t0
        resto = ""
        if fracao > 0.03 and decorrido > 5:
            falta = decorrido / fracao * (1 - fracao)
            resto = "  faltam ~%s" % (_tempo(falta) if falta >= 5 else "segundos")
        txt = "      %s%s %3d%%  %s%s" % ("█" * cheio, "░" * (self.LARGURA - cheio), int(fracao * 100),
                                         etapa, resto)
        try:
            import shutil
            txt = txt[:shutil.get_terminal_size((80, 20)).columns - 1]
        except Exception:
            pass
        sys.stdout.write("\r" + txt + " " * max(self.tam - len(txt), 0))
        sys.stdout.flush()
        self.tam = len(txt)

    def limpa(self):
        if self.ativa and self.tam:
            sys.stdout.write("\r" + " " * self.tam + "\r")
            sys.stdout.flush()
            self.tam = 0


def converter_um(entrada, saida, barra=None):
    """Converte e relê o resultado com o catálogo 2023. Devolve (ok, ano de origem, texto)."""
    import conversor, lote
    barra = barra or Barra()
    try:
        ano = conversor.conferir_entrada(entrada)
    except conversor.ErroDeEntrada as e:
        return False, None, str(e)
    conversor.PROGRESSO = barra.conversao
    try:
        os.makedirs(os.path.dirname(os.path.abspath(saida)), exist_ok=True)
        conversor.converter_arquivo(entrada, saida)
    except Exception as e:
        barra.limpa()
        traceback.print_exc()
        return False, ano, "não foi possível converter (%s: %s)" % (type(e).__name__, str(e)[:200])
    finally:
        conversor.PROGRESSO = None
    try:
        problemas = lote.verificar(saida, barra.conferencia)
    except Exception as e:
        problemas = ["a conferência quebrou: %s: %s" % (type(e).__name__, str(e)[:200])]
    if problemas:
        return False, ano, "gravado, mas a releitura achou problema: %s" % "; ".join(problemas)[:300]
    return True, ano, os.path.basename(saida)


def _tempo(s):
    return "%.0f s" % s if s < 90 else "%d min %02d s" % (s // 60, s % 60)


def uso():
    print("Conversor para Revit 2023  v%s" % VERSAO)
    print()
    print("Arraste famílias (.rfa), projetos (.rvt) ou pastas sobre este programa.")
    print("Cada arquivo do Revit 2024, 2025, 2026 ou 2027 vira <nome>%s ao lado do original." % SUFIXO)
    print("O arquivo original não é alterado.")
    print()
    print("Pelo terminal:  Conversor2023.exe <arquivos ou pastas> [--saida PASTA] [--sem-pausa]")


def titulo(texto):
    """Título da janela do console (aparece na barra de tarefas)."""
    try:
        import ctypes
        ctypes.windll.kernel32.SetConsoleTitleW(texto)
    except Exception:
        pass


def pausar(sem_pausa):
    if sem_pausa or not sys.stdin or not sys.stdin.isatty():
        return
    try:
        # descarta o que foi digitado durante a conversão: um ENTER apertado na espera fechava a janela no fim
        import msvcrt
        while msvcrt.kbhit():
            msvcrt.getwch()
    except Exception:
        pass
    try:
        input("\nPressione ENTER para fechar...")
    except EOFError:
        pass


def principal(args):
    sem_pausa = "--sem-pausa" in args
    args = [a for a in args if a != "--sem-pausa"]
    pasta_saida = None
    if "--saida" in args:
        i = args.index("--saida")
        if i + 1 >= len(args):
            print("ERRO: --saida precisa do caminho de uma pasta.")
            pausar(sem_pausa)
            return 2
        pasta_saida = args[i + 1]
        args = args[:i] + args[i + 2:]
    if any(a in ("-h", "--help", "--ajuda", "/?") for a in args) or not args:
        uso()
        pausar(sem_pausa)
        return 0 if args else 1
    faltando = [a for a in args if not os.path.exists(a)]
    for a in faltando:
        print("ERRO: não encontrado: %s" % a)
    arquivos = juntar_arquivos([a for a in args if os.path.exists(a)])
    if not arquivos:
        print("ERRO: nenhum arquivo .rfa ou .rvt para converter.")
        pausar(sem_pausa)
        return 2

    print("Conversor para Revit 2023  v%s" % VERSAO)
    print("%d arquivo(s). Projetos grandes podem levar alguns minutos.\n" % len(arquivos))
    falhas = erros = 0          # erros: falhas de conversão (as recusas de versão não contam)
    inicio = time.time()
    for n, f in enumerate(arquivos, 1):
        print("[%d/%d] %s" % (n, len(arquivos), os.path.basename(f)))
        t = time.time()
        barra = Barra(os.path.basename(f))
        ok, ano, texto = converter_um(f, destino_de(f, pasta_saida), barra)
        barra.limpa()
        if ok:
            print("      OK   Revit %s -> 2023 em %s: %s" % (ano, _tempo(time.time() - t), texto))
        else:
            falhas += 1
            erros += ano is not None
            print("      FALHOU: %s" % texto)
    print("\n%d de %d convertido(s) em %s." % (len(arquivos) - falhas, len(arquivos), _tempo(time.time() - inicio)))
    titulo("Conversor 2023 - terminado: %d de %d" % (len(arquivos) - falhas, len(arquivos)))
    if erros:
        print("Se um arquivo que abre normalmente no Revit falhou, abra uma issue no GitHub com a mensagem acima.")
    pausar(sem_pausa)
    return 1 if falhas else 0


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    for fluxo in (sys.stdout, sys.stderr):
        if fluxo is not None and hasattr(fluxo, "reconfigure"):
            fluxo.reconfigure(encoding="utf-8", errors="replace")
    import pythoncom          # o pywin32 regrava o arquivo por COM
    pythoncom.CoInitialize()
    sys.exit(principal(sys.argv[1:]))
