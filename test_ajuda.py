"""/ajuda lista todo comando do bot.

Revisao de 15/10: 8 comandos existiam e nao apareciam no /ajuda (/extrato_dia,
/backup_agora, /conferir_amigos, /quem_e, /diag_albion, /conferencia,
/arquivar, /configurar_cargo_entrada) — quem nao sabia o nome nunca achava.

Le os comandos registrados em cada cog (a fonte e' o @app_commands.command) e
executa o /ajuda pra conferir a SAIDA. Uso:  python test_ajuda.py

Dezembro (UX-11): o /meu-saldo ficava de fora porque a busca não aceitava hífen no
nome, e a ajuda dizia "player" onde o próprio comando dizia "membro".
"""
import ast
import asyncio
import pathlib
import re
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import help_cmd
import permissions

raiz = pathlib.Path(__file__).parent
comandos = {}       # nome -> descrição que o Discord mostra
for f in raiz.glob('*.py'):
    if f.name.startswith('test_'):
        continue
    for n in ast.walk(ast.parse(f.read_text(encoding='utf-8'))):
        if isinstance(n, ast.Call) and ast.unparse(n.func) == 'app_commands.command':
            k = {x.arg: x.value.value for x in n.keywords if isinstance(x.value, ast.Constant)}
            comandos[k['name']] = k['description']
checar(len(comandos) >= 40, f'achou os comandos registrados ({len(comandos)})')

enviado = {}


class Resp:
    async def send_message(self, *a, embed=None, **kw):
        enviado['embed'] = embed


permissions.has_permission = lambda u, p: True
permissions.can_manage_events = lambda u: True
permissions.is_financial = lambda u: True
cog = help_cmd.HelpCog.__new__(help_cmd.HelpCog)
inter = types.SimpleNamespace(user=types.SimpleNamespace(), response=Resp())
asyncio.run(help_cmd.HelpCog.ajuda.callback(cog, inter))
texto = ' '.join(f.value for f in enviado['embed'].fields)
faltando = sorted(c for c in comandos if f'/{c}`' not in texto)
checar(not faltando, f'todo comando aparece no /ajuda (faltando: {faltando})')
checar(all(len(f.value) <= 1024 for f in enviado['embed'].fields), 'nenhum grupo passa do limite do Discord')

# "player" em saldo, extrato e lista (serve para quem já saiu); "membro" só quando a
# frase é sobre estar na guild. "jogador" quem barra é o test_acentos.py.
ajuda = dict(re.findall(r'`/([a-z_-]+)` — (.+)', '\n'.join(f.value for f in enviado['embed'].fields)))


def termos(frase):
    return set(re.findall(r'\b(player|membro)', frase.lower()))


divergem = sorted(c for c, d in comandos.items()
                  if termos(d) and termos(ajuda.get(c, '')) and termos(d) != termos(ajuda[c]))
checar(not divergem, f'a ajuda e o comando chamam a pessoa do mesmo jeito (divergem: {divergem})')
contas = [c for c in comandos if 'saldo' in c or 'extrato' in c]
trocados = sorted(c for c in contas if 'membro' in termos(comandos[c]) | termos(ajuda.get(c, '')))
checar(len(contas) >= 9 and not trocados, f'comando de saldo e de extrato diz "player" (de {len(contas)}, trocados: {trocados})')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: /ajuda completo')
