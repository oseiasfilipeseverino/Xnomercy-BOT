"""Quem falta ligar: a conta do Discord de cada personagem da guild (V3-11, V3-16 e C-04).

Em 27/12/2026, 30 das 118 pessoas da guild no jogo não tinham o Discord ligado: o regear
delas não era conferido sozinho e a advertência não chegava por DM. O bot só ligava quem
tinha [NM], e o canal de logs recebia o mesmo aviso de apelido a cada 6 horas (37 em uma
semana, sobre 2 pessoas).

Agora liga quem tem o nome exato, com qualquer tag ou sem tag, e manda um resumo por dia,
só quando aparece alguém novo. Discord e banco são de mentira.
Uso:  python test_quem_falta_ligar.py
"""
import asyncio
import contextlib
import io
import json
import os
import pathlib
import sys
import types

os.environ['DATABASE_URL'] = 'postgresql://x:x@127.0.0.1:1/x'
sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import auto_purge as ap
import database

MEMBRO, AMIGO = types.SimpleNamespace(name='Membro'), types.SimpleNamespace(name='Amigo')
config, vinculos, faltas = {}, {}, {}


def vincular(pares):
    novos = 0
    for did, nome in pares:
        if did not in vinculos and nome.lower() not in {v.lower() for v in vinculos.values()}:
            vinculos[did] = nome
            novos += 1
    return novos


def somar(did, nome):
    faltas[did] = faltas.get(did, 0) + 1
    return faltas[did]


BANCO = {'get_config': lambda chave, *a: config.get(chave, ''), 'set_config': config.__setitem__,
         'vincular_quem_falta': vincular, 'personagens_vinculados': lambda: dict(vinculos),
         'purge_strike_add': somar, 'purge_strike_clear': lambda did: faltas.pop(did, None)}


async def run_db(fn, *a, **kw):
    return BANCO[fn.__name__](*a)

database.run_db = run_db


class Canal:
    def __init__(self, erro=None):
        self.erro, self.recebeu = erro, []

    async def send(self, texto=None, embed=None, allowed_mentions=None):
        if self.erro:
            raise self.erro
        self.recebeu.append(texto or embed.description)
        assert allowed_mentions is not None and allowed_mentions.users is False, 'pinga gente'


class Pessoa:
    def __init__(self, i, nick, cargos=(MEMBRO,), bot=False):
        self.id, self.nick, self.display_name, self.bot = i, nick, nick, bot
        self.mention, self.roles = f'<@{i}>', list(cargos)

    async def remove_roles(self, cargo, **kw):
        self.roles.remove(cargo)

    async def add_roles(self, cargo, **kw):
        self.roles.append(cargo)

    async def edit(self, nick=None, **kw):
        self.nick = nick


canais = {}
guild = types.SimpleNamespace(roles=[MEMBRO, AMIGO], members=[], get_channel=canais.get)
cog = ap.AutoPurgeCog.__new__(ap.AutoPurgeCog)
cog._get_guild, cog._get_albion_guild_id = (lambda: guild), (lambda: 'g')
ENCHE = [f'Enche{i}' for i in range(8)]        # a lista do jogo precisa de um tamanho normal
FILA = [Pessoa(900 + i, f'[NM] {n}') for i, n in enumerate(ENCHE)]


def ciclo(pessoas, no_jogo, dia='2026-12-28', oficial=None):
    """Um ciclo inteiro. Devolve (o que foi para o canal de logs, o que saiu no log do servidor)."""
    lista = {n.lower(): n for n in [*ENCHE, *no_jogo]}
    guild.members = [*FILA, *pessoas]
    cog._get_guild_members_albion = lambda gid: dict(lista)
    cog._get_contagem_oficial = lambda gid: len(lista) if oficial is None else oficial
    ap._hoje = lambda: dia
    antes = len(canais[5].recebeu) if 5 in canais else 0
    saida = io.StringIO()
    with contextlib.redirect_stdout(saida), contextlib.redirect_stderr(saida):
        asyncio.run(ap.AutoPurgeCog.purge_check_task.coro(cog))
    return (canais[5].recebeu[antes:] if 5 in canais else []), saida.getvalue()


def zerar(**ligados):
    config.clear(), vinculos.clear(), faltas.clear(), canais.clear()
    config['channel_logs'], canais[5] = '5', Canal()
    vinculos.update({k.strip('_'): v for k, v in ligados.items()})


print('\n-- liga quem tem o nome exato, com qualquer tag ou sem tag')
zerar()
gente = [Pessoa(1, 'Ana'), Pessoa(2, '[Vice. Lider] Bia 🏹'), Pessoa(3, '[NM] Caio'),
         Pessoa(4, '[NM] Davi'), Pessoa(5, 'davi', cargos=()),      # dois com o mesmo nome
         Pessoa(6, 'Eva', cargos=()),                               # na guild do jogo, sem o cargo Membro
         Pessoa(7, 'Gil Mau'),                                      # "Gil" existe na guild, e não é ele
         Pessoa(8, 'Musica', bot=True)]
JOGO = ['Ana', 'Bia', 'Caio', 'Davi', 'Eva', 'Fabio', 'Gil', 'Musica']
postou, log = ciclo(gente, JOGO)
checar({k: v for k, v in vinculos.items() if int(k) < 900} == {'1': 'Ana', '2': 'Bia', '3': 'Caio'},
       f'sem tag, com outra tag e com [NM] ({ {k: v for k, v in vinculos.items() if int(k) < 900} })')

print('\n-- e conta para o recrutador quem ficou faltando')
checar(len(postou) == 1, f'uma mensagem só ({len(postou)}) {log[-300:] if not postou else ""}')
t = postou[0] if postou else ''
checar('/registrar' in t, 'diz o que fazer')
checar(all(n in t for n in ('Fabio', 'Gil', 'Musica')), 'quem está no jogo e não tem Discord ligado')
checar(not any(f'`{n}`' in t for n in ('Ana', 'Bia', 'Caio', *ENCHE)), 'quem está ligado não aparece')
linha = next((x for x in t.splitlines() if 'Davi' in x), '')
checar('<@4>' in linha and '<@5>' in linha, f'dois com o mesmo nome: mostra os dois, não escolhe ({linha!r})')
linha = next((x for x in t.splitlines() if 'Eva' in x), '')
checar('<@6>' in linha and 'Membro' in linha, f'parece ser alguém que está sem o cargo Membro ({linha!r})')
checar('<@7>' in t and '<@8>' not in t, 'quem tem Membro e não tem nome da guild aparece; robô, não')

print('\n-- quem tem Membro e saiu da guild no jogo')
zerar(_2='IaraReal')
gente = [Pessoa(1, 'Hugo'), Pessoa(2, '[Staff] Iara'), Pessoa(3, '[NM] Joaninha')]
postou, log = ciclo(gente, [])
t = postou[0] if postou else ''
checar('<@1>' in t, 'sem registro e com apelido que não é de ninguém da guild')
linha = next((x for x in t.splitlines() if '<@2>' in x), '')
checar('IaraReal' in linha, f'registrado com um personagem que não está mais na guild: diz qual ({linha!r})')
checar('<@3>' not in t and faltas == {'3': 1}, f'quem tem [NM] o bot já confere e tira sozinho: não entra na lista ({faltas})')

print('\n-- uma vez por dia, e só quando aparece alguém novo')
zerar()
hugo, ivo, lia = Pessoa(1, 'Hugo'), Pessoa(2, 'Ivo'), Pessoa(3, 'Lia')
postou, _ = ciclo([hugo], [])
checar(len(postou) == 1, 'primeira vez: manda')
postou, _ = ciclo([hugo], [])
checar(postou == [], 'mesmo dia, nada novo: não manda')
postou, _ = ciclo([hugo], [], dia='2026-12-29')
checar(postou == [], 'outro dia, nada novo: não manda')
postou, _ = ciclo([hugo, ivo], [], dia='2026-12-29')
checar(len(postou) == 1 and '<@1>' in postou[0] and '<@2>' in postou[0], 'apareceu alguém: manda a lista inteira')
novas = [x for x in (postou[0] if postou else '').splitlines() if '🆕' in x]
checar(len(novas) == 1 and '<@2>' in novas[0], f'e marca quem é novo ({novas})')
postou, _ = ciclo([hugo, ivo, lia], [], dia='2026-12-29')
checar(postou == [], 'mais alguém no mesmo dia: espera')
postou, _ = ciclo([hugo, ivo, lia], [], dia='2026-12-30')
checar(len(postou) == 1 and '<@3>' in postou[0], 'e sai no dia seguinte')
postou, _ = ciclo([hugo], [], dia='2026-12-31')
checar(postou == [], 'gente que saiu da lista não é novidade')
postou, _ = ciclo([hugo, ivo], [], dia='2027-01-01')
checar(len(postou) == 1, 'mas se voltar para a lista, é')
postou, _ = ciclo([], [], dia='2027-01-02')
checar(postou == [], 'lista vazia: nenhuma mensagem')

print('\n-- apelido enfeitado ou com uma letra trocada: um aviso, não um a cada 6 horas (V3-16)')
zerar()
gente = [Pessoa(1, '[NM] Montanhá'), Pessoa(2, '[NM] Tempesta')]
postou, _ = ciclo(gente, ['Montanh4x', 'Tmpasta'])
t = '\n'.join(postou)
checar(len(postou) == 1 and '<@1>' in t and '<@2>' in t and 'Tmpasta' in t, f'os dois num aviso só ({len(postou)})')
repetidos = sum(len(ciclo(gente, ['Montanh4x', 'Tmpasta'], dia=f'2026-12-{d}')[0]) for d in (28, 28, 28, 29, 29, 30))
checar(repetidos == 0, f'e não repete ({repetidos})')

print('\n-- o registro vale mais que o apelido')
zerar(_1='Montanh4', _2='NomeNoJogo')
gente = [Pessoa(1, '[NM] Montanhá 🏹'), Pessoa(2, '[NM] OutroNome')]
for dia in ('2026-12-28', '2026-12-29', '2026-12-30'):
    postou, _ = ciclo(gente, ['Montanh4', 'NomeNoJogo'], dia=dia)
    checar(postou == [], f'{dia}: registrado e na guild, com qualquer apelido: nenhum aviso ({postou})')
checar(faltas == {} and all(MEMBRO in p.roles for p in gente), f'nem falta, nem perda de cargo ({faltas})')
def cair(): raise RuntimeError('banco fora')
ler, BANCO['personagens_vinculados'] = BANCO['personagens_vinculados'], cair
log = ''.join(ciclo(gente, ['Montanh4', 'NomeNoJogo'], dia=f'2027-01-0{d}')[1] for d in (1, 2, 3))
BANCO['personagens_vinculados'] = ler
checar(faltas == {} and all(MEMBRO in p.roles for p in gente) and 'banco fora' in log,
       f'sem conseguir ler os registros, o ciclo para: não tira o cargo de quem está registrado ({faltas})')

print('\n-- só fala com a lista inteira na mão')
zerar()
postou, _ = ciclo([Pessoa(1, 'Hugo')], [], oficial=40)
checar(postou == [] and ap.FALTA_LIGAR not in config, f'lista de 8 para uma guild de 40: não acusa ninguém ({postou})')
postou, _ = ciclo([Pessoa(1, 'Hugo')], [])
checar(len(postou) == 1, 'na volta seguinte, com a lista inteira, manda')

print('\n-- o canal')
zerar()
config['channel_recrutamento'], canais[6] = '6', Canal()
postou, _ = ciclo([Pessoa(1, 'Hugo')], [])
checar(postou == [] and len(canais[6].recebeu) == 1, 'com o canal de recrutamento escolhido, vai para ele e não para os logs')
zerar()
canais[5] = Canal(erro=RuntimeError('sem acesso'))
_, log = ciclo([Pessoa(1, 'Hugo')], [])
checar('sem acesso' in log, f'se o aviso não sai, o log diz por quê ({log.strip().splitlines()[-1:]})')
canais[5] = Canal()
postou, _ = ciclo([Pessoa(1, 'Hugo')], [])
checar(len(postou) == 1, 'e tenta de novo na volta seguinte, no mesmo dia')
zerar()
config[ap.FALTA_LIGAR] = 'isto não é JSON'
postou, _ = ciclo([Pessoa(1, 'Hugo')], [])
checar(len(postou) == 1 and json.loads(config[ap.FALTA_LIGAR]), 'anotação estragada no banco não cala o aviso')
import welcome
funcoes = [c.value for c in welcome.WelcomeCog.configurar_canal._params['funcao'].choices]
checar('channel_recrutamento' in funcoes, f'/configurar_canal tem o recrutamento na lista ({funcoes})')

print('\n-- lista enorme cabe na mensagem')
zerar()
muitos = [Pessoa(10 ** 17 + i, f'Fulano{i} Sobrenome') for i in range(150)]
postou, _ = ciclo(muitos, [f'Personagem{i:03d}' for i in range(150)])
checar(len(postou) == 1 and len(postou[0]) <= 4096, f'corta ({len(postou[0]) if postou else 0} letras)')
checar(postou and 'mais' in postou[0].splitlines()[-1], f'e diz quantos ficaram de fora ({postou[0].splitlines()[-1] if postou else ""!r})')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: liga quem dá, e conta uma vez quem falta')
