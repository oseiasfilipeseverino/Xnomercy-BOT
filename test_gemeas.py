"""O que existe no bot E no site é igual, ou diferente de propósito.

Quem confere é o test_gemeas.py do site; ele é chamado daqui para rodar também quando só o bot
muda. Sem a pasta do site ao lado (é o caso do GitHub), pula.
Uso:  python test_gemeas.py
"""
import pathlib
import subprocess
import sys

TESTE = pathlib.Path(__file__).resolve().parent.parent / 'SITE XNOMERCY CLAUDE' / 'test_gemeas.py'
if not TESTE.exists():
    print('  (sem a pasta do site ao lado: pulado)')
    sys.exit(0)
sys.exit(subprocess.run([sys.executable, str(TESTE)]).returncode)
