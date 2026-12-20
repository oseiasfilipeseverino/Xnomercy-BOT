"""Mensagens do bot só com as 3 cores do kit de identidade visual (cores.py).

Revisão de 15/10: eram 10 cores soltas (gold, dark_gold, yellow, blurple,
purple, orange, dois hex) e cada mensagem parecia de um app diferente.
Revisão de dezembro (ID-1): o bot ainda usava o ouro e o vermelho de antes do
kit, e um âmbar que o kit não tem. Decisão de 20/12: o âmbar sai do bot.

Executa o /ajuda e confere a cor que sai; fixa os valores do kit; barra cor
solta nova no código e `cores.X` que não existe (só quebraria na hora do aviso).
Uso:  python test_cores.py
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


import cores
import help_cmd
import permissions

AQUI = pathlib.Path(__file__).parent
PRODUCAO = [f for f in sorted(AQUI.glob('*.py')) if not f.name.startswith('test_')]

print('-- valores do kit (Identidade Visual XnoMercy/cores/tokens.css)')
checar(cores.OURO.value == 0xC8963E, f'OURO = --xm-ouro #C8963E ({cores.OURO})')
checar(cores.VERMELHO.value == 0xD7261E, f'VERMELHO = --xm-cobra #D7261E ({cores.VERMELHO})')
checar(cores.VERDE.value == 0x49AA19, f'VERDE = --xm-sucesso #49AA19 ({cores.VERDE})')
checar(not hasattr(cores, 'AMBAR'), 'o âmbar saiu do bot (não está no kit)')
checar(cores.TODAS == (cores.OURO, cores.VERMELHO, cores.VERDE), 'TODAS = as 3 cores')

print('\n-- o /ajuda')
enviado = {}


class Resp:
    async def send_message(self, *a, embed=None, **kw):
        enviado['embed'] = embed


permissions.has_permission = lambda u, p: True
permissions.can_manage_events = lambda u: True
permissions.is_financial = lambda u: True
cog = help_cmd.HelpCog.__new__(help_cmd.HelpCog)
asyncio.run(help_cmd.HelpCog.ajuda.callback(cog, types.SimpleNamespace(user=types.SimpleNamespace(), response=Resp())))
checar(enviado['embed'].color in cores.TODAS, f'/ajuda sai com cor da marca ({enviado["embed"].color})')

print('\n-- o código')
soltas = []
for f in PRODUCAO:
    if f.name == 'cores.py':
        continue
    texto = f.read_text(encoding='utf-8')
    soltas += [f'{f.name}: {m}' for m in re.findall(r'discord\.Colou?r\.\w+\(\)|colou?r\s*=\s*0x[0-9a-fA-F]{6}', texto)]
checar(not soltas, f'nenhuma cor solta fora de cores.py ({soltas[:4]})')

# cores.AMBAR dentro de uma função só quebra quando aquele aviso sai (AttributeError
# engolido por um except): conferir que todo cores.X usado no código existe.
usos, inexistentes = 0, []
for f in PRODUCAO:
    for no in ast.walk(ast.parse(f.read_text(encoding='utf-8'))):
        if isinstance(no, ast.Attribute) and isinstance(no.value, ast.Name) and no.value.id == 'cores':
            usos += 1
            if not hasattr(cores, no.attr):
                inexistentes.append(f'{f.name}:{no.lineno} cores.{no.attr}')
checar(usos > 50, f'a varredura acha os usos de cores.X ({usos})')
checar(not inexistentes, f'todo cores.X usado existe ({inexistentes[:4]})')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: cores da marca')
