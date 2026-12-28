"""Apelido diferente do nome no Albion NAO e' saida da guild.

Em 19/08/2026 apareceu gente rebaixada pra [AMG] no Discord estando DENTRO da
guild (print do jogo). Consultando a API na hora, ela devolvia os 171 membros, e
TODOS os rebaixados estavam la. O bot comparava o APELIDO DO DISCORD com a lista
e, nao achando, concluia "saiu da guild". Mas "nao achei" tem duas causas
identicas na aparencia:

    1. a pessoa saiu mesmo
    2. o apelido do Discord nao e' igual ao nome no Albion

    Discord "Tempesta"   ->  Albion "Tmpasta"
    Discord "LoboCinza"  ->  Albion "LoboCiinza"

A causa 2 e' PERMANENTE. Por isso o sistema de 2 strikes nao protegia: a pessoa
levava strike todo ciclo ate cair, e caia de novo depois de reajustada.

Os nomes daqui sao inventados, com as mesmas diferencas dos casos reais (duas
letras de 8, uma letra a mais, so' maiuscula, numero no lugar da letra).

Uso:  python test_purge_apelido.py
"""
import asyncio
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import auto_purge as ap
import database

GUILD = ['Tmpasta', 'LoboCiinza', 'EstrelinhaXyz', 'RaioAzul25', 'ferreiroz',
         'pedra222', 'Montanh4', 'Zumbido', 'Elfoverde', 'MagoSereno',
         'Gatinnno', 'baronesa2345', 'TrovaoDuplo', 'PanelaDeBarro']
MAPA = {n.lower(): n for n in GUILD}


def achar(apelido):
    return ap._parecido_na_guild([apelido], MAPA, MAPA)


print('\n-- os tipos de diferenca que o log registrou')
for apelido, esperado in [('Tempesta', 'Tmpasta'),
                          ('LoboCinza', 'LoboCiinza'),
                          ('Estrelinhaxyz', 'EstrelinhaXyz'),
                          ('Montanha', 'Montanh4'),
                          ('RaioAzul25', 'RaioAzul25'),
                          ('ferreiroz', 'ferreiroz')]:
    checar(achar(apelido) == esperado, f'{apelido} e reconhecido como {esperado}')

print('\n-- quem saiu de verdade continua sendo detectado')
for saiu in ['FulanoQueSaiu', 'PessoaAleatoria99', 'NomeInventado42', 'xyz123']:
    checar(achar(saiu) is None, f'{saiu} nao e aproximado de ninguem')

print('\n-- o corte foi calibrado, nao chutado')
checar(hasattr(ap, 'SEMELHANCA_MINIMA'), 'o corte tem nome proprio')
checar(0.70 <= ap.SEMELHANCA_MINIMA <= 0.80,
       f'esta na faixa medida contra a guild real (esta {ap.SEMELHANCA_MINIMA})')
# Acima de 0.80 o par mais diferente escapa — foi assim que ele passou na 1a tentativa.
import difflib
r = difflib.SequenceMatcher(None, 'tempesta', 'tmpasta').ratio()
checar(ap.SEMELHANCA_MINIMA <= r,
       f'o corte cabe o Tempesta/Tmpasta (semelhanca {r:.2f})')

print('\n-- o ciclo NAO rebaixa quem tem nome parecido')
MEMBRO, AMIGO = types.SimpleNamespace(name='Membro'), types.SimpleNamespace(name='Amigo')
perdeu, avisos, faltas = [], [], {'1': 1, '2': 1}       # os dois ja tinham uma falta antiga


def pessoa(i, nick):
    async def tirar(papel, **kw): perdeu.append(nick)
    async def nada(*a, **kw): pass
    return types.SimpleNamespace(id=i, nick=nick, display_name=nick, mention=f'<@{i}>', bot=False,
                                 roles=[MEMBRO], remove_roles=tirar, add_roles=nada, edit=nada)


def somar(did, nome):
    faltas[did] = faltas.get(did, 0) + 1
    return faltas[did]


async def run_db(fn, *a):
    return {'purge_strike_add': somar, 'purge_strike_clear': lambda did: faltas.pop(did, None),
            'vincular_quem_falta': lambda pares: 0, 'personagens_vinculados': dict, 'set_config': lambda *x: None, 
            'get_config': lambda *x: '77'}[fn.__name__](*a)


async def enviar(texto=None, embed=None, **kw): avisos.append(texto or embed.description)
canal = types.SimpleNamespace(send=enviar)
servidor = types.SimpleNamespace(roles=[MEMBRO, AMIGO], get_channel=lambda cid: canal,
                                 members=[pessoa(1, '[NM] Tempesta'), pessoa(2, '[NM] FulanoQueSaiu')])
cog = ap.AutoPurgeCog.__new__(ap.AutoPurgeCog)
cog._get_guild = lambda: servidor
cog._get_albion_guild_id = lambda: 'g'
cog._get_guild_members_albion = lambda gid: dict(MAPA)
cog._get_contagem_oficial = lambda gid: len(GUILD)
original, database.run_db = database.run_db, run_db
try:
    asyncio.run(ap.AutoPurgeCog.purge_check_task.coro(cog))
finally:
    database.run_db = original
checar(perdeu == ['[NM] FulanoQueSaiu'], f'so quem saiu perde o cargo ({perdeu})')
checar('1' not in faltas, f'a falta antiga de quem tem nome parecido e ZERADA (senao ela ainda derruba) ({faltas})')
checar(any('Tempesta' in a and 'Tmpasta' in a and '<@1>' in a for a in avisos),
       'e a lideranca recebe os dois nomes pra arrumar o apelido')

print('\n-- afericao')
checar(achar('Tempesta') is not None and achar('Tempesta_totalmente_outro') is None,
       'o detector distingue os dois casos (senao aceitaria qualquer coisa)')

if falhas:
    print(f'\nFALHOU: {len(falhas)}\n')
    for f in falhas:
        print(f'  - {f}')
    sys.exit(1)
print('\nOK: apelido divergente nao vira rebaixamento')
