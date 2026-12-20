"""Erro capturado sai na saída de erro (QUA-01, revisão de dezembro).

O print de um `except` ia para a saída comum, que o Railway marca como "info":
nos 7 dias antes da revisão, os 11 erros que o bot capturou (entre eles os 5
tickets que não abriram e as 4 recusas da lista do regear) apareceram como info,
e o filtro de erro do Railway mostrava só os avisos da biblioteca.

Duas partes: (1) erros de verdade, provocados, saem na saída de erro; (2) todo
print dentro de `except Exception` do código do bot vai para sys.stderr — menos
os avisos de tráfego normal listados em ESPERADOS.

Uso:  python test_erros_no_stderr.py
"""
import ast
import asyncio
import contextlib
import io
import pathlib
import sys
import types

AQUI = pathlib.Path(__file__).parent
sys.path.insert(0, str(AQUI))
from discord.ext import tasks
tasks.Loop.start = lambda self, *a, **k: None      # nenhum laço de verdade roda

import database
import regear

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


def capturar(fn):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        r = fn()
    return r, out.getvalue(), err.getvalue()


print('-- (1) erros provocados')


class ConexaoQuebrada:
    def cursor(self):
        raise RuntimeError('banco fora (teste config)')


orig = database.get_connection, database.release, database.run_db
database.get_connection = lambda: ConexaoQuebrada()
database.release = lambda conn: None
r, out, err = capturar(lambda: database.get_config('qualquer'))
checar(r == '' and 'banco fora (teste config)' in err, f'get_config com o banco fora: o erro sai na saída de erro ({err!r})')
checar('banco fora' not in out, 'e não na saída comum')


async def run_db_quebrado(fn, *a, **k):
    raise RuntimeError('banco fora (teste lista)')

database.run_db = run_db_quebrado
r, out, err = capturar(lambda: asyncio.run(regear.atualizar_lista(types.SimpleNamespace(id=1))))
checar('lista de compras não atualizada' in err and 'banco fora (teste lista)' in err,
       f'lista do regear que não atualiza: sai na saída de erro ({err!r})')
checar('banco fora' not in out, 'e não na saída comum')
database.get_connection, database.release, database.run_db = orig

print('\n-- (2) todo print em except Exception do bot vai para sys.stderr')
# Tráfego normal, não erro: a colisão no índice único é alguém que chegou antes.
ESPERADOS = ('ja tem um aberto', 'ja ocupado')
GENERICOS = {'Exception', 'BaseException'}


def generico(tipo):
    if tipo is None:
        return True
    if isinstance(tipo, ast.Tuple):
        return any(generico(x) for x in tipo.elts)
    return isinstance(tipo, ast.Name) and tipo.id in GENERICOS


def vai_pro_stderr(chamada):
    return any(k.arg == 'file' and ast.unparse(k.value) == 'sys.stderr' for k in chamada.keywords)


vistos, fora = 0, []
for arq in sorted(AQUI.glob('*.py')):
    if arq.name.startswith('test'):
        continue
    fonte = arq.read_text(encoding='utf-8')
    for h in ast.walk(ast.parse(fonte)):
        if not isinstance(h, ast.ExceptHandler) or not generico(h.type):
            continue
        pilha = list(h.body)
        while pilha:
            n = pilha.pop()
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            pilha.extend(ast.iter_child_nodes(n))
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == 'print'):
                continue
            trecho = ast.get_source_segment(fonte, n) or ''
            if any(e in trecho for e in ESPERADOS):
                continue
            vistos += 1
            if not vai_pro_stderr(n):
                fora.append(f'{arq.name}:{n.lineno}')
checar(vistos > 100, f'a varredura achou os prints ({vistos}); se achar 0, o teste não vale')
checar(not fora, f'nenhum na saída comum ({len(fora)}: {", ".join(fora[:12])}{" ..." if len(fora) > 12 else ""})')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: erro capturado aparece como erro no Railway')
