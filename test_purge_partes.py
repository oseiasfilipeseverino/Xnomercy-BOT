"""As partes do auto-purge, cada uma sozinha.

O ciclo inteiro era uma função de 295 linhas. Em 22/12/2026 foi dividido, e o antigo e o
novo foram comparados em milhares de situações sorteadas: mesmas consultas, mesmos avisos,
mesmos cargos. Os testes test_purge_*.py rodam o ciclo inteiro; aqui ficam os casos que
são mais fáceis de ver numa parte só.

Discord e banco são de mentira.
Uso:  python test_purge_partes.py
"""
import asyncio
import contextlib
import inspect
import io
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


import discord

import auto_purge as ap
import database

PROIBIDO = discord.Forbidden(types.SimpleNamespace(status=403, reason='Forbidden'), 'sem permissão')
MEMBRO, AMIGO = types.SimpleNamespace(name='Membro'), types.SimpleNamespace(name='Amigo')
config, canais, zerados = {}, {}, []
RESPOSTAS = {'purge_strike_add': ap.STRIKES_TO_PURGE, 'vincular_quem_falta': 0, 'personagens_vinculados': {}}


async def run_db(fn, *a, **k):
    if fn.__name__ == 'get_config':
        return config.get(a[0])
    if fn.__name__ == 'set_config':
        config[a[0]] = a[1]
        return None
    if fn.__name__ == 'purge_strike_clear':
        zerados.append(a[0])
        return None
    if fn.__name__ in RESPOSTAS:
        return RESPOSTAS[fn.__name__]
    raise AssertionError(f'consulta inesperada: {fn.__name__}')

database.run_db = run_db


class Canal:
    def __init__(self, erro=None):
        self.erro, self.recebeu = erro, []

    async def send(self, texto=None, embed=None, allowed_mentions=None):
        if self.erro:
            raise self.erro
        self.recebeu.append((texto, embed, allowed_mentions))


class Pessoa:
    """Alguém do servidor. `erro`: {ação: o que o Discord responde}."""
    def __init__(self, i, nick, erro=None):
        self.id, self.nick, self.display_name = i, nick, nick
        self.mention, self.bot, self.roles, self.erro = f'<@{i}>', False, [MEMBRO], erro or {}

    async def remove_roles(self, role, reason=None):
        if 'tirar' in self.erro:
            raise self.erro['tirar']
        self.roles.remove(role)

    async def add_roles(self, role, reason=None):
        if 'por' in self.erro:
            raise self.erro['por']
        self.roles.append(role)

    async def edit(self, nick=None, reason=None):
        if 'apelido' in self.erro:
            raise self.erro['apelido']
        self.nick = nick


def rodar(coro):
    """(o que devolveu, o que saiu no log)"""
    saida = io.StringIO()
    with contextlib.redirect_stdout(saida), contextlib.redirect_stderr(saida):
        r = asyncio.run(coro)
    return r, saida.getvalue()


cog = ap.AutoPurgeCog.__new__(ap.AutoPurgeCog)
guild = types.SimpleNamespace(get_channel=lambda i: canais.get(i), roles=[MEMBRO, AMIGO], members=[])
PARTES = ('_um_ciclo', '_ler_lista', '_cargos', '_gravar_vinculos', '_conferir_apelidos', '_confirmar_ausentes',
          '_tirar_quem_reapareceu', '_quem_sai', '_confirmacao_vale', '_rebaixar', '_anunciar_saidas',
          '_canal_do_recrutamento', '_ultimo_resumo', '_avisar_quem_falta')
faltam = [p for p in PARTES if not hasattr(cog, p)]
checar(not faltam, f'o ciclo está dividido ({faltam})')

if not faltam:
    print('\n-- rebaixar uma pessoa')
    p = Pessoa(1, '[NM] Fulano 🏹')
    erro, log = rodar(cog._rebaixar(p, ['Fulano 🏹', 'Fulano'], MEMBRO, AMIGO))
    checar(erro == '' and p.roles == [AMIGO] and p.nick == '[AMG] Fulano', f'troca o cargo e o apelido, sem o emoji ({p.nick})')
    checar(zerados == ['1'], f'e zera as faltas: se voltar para a guild, não cai na primeira (V3-14) ({zerados})')
    p = Pessoa(1, '[NM] Dono', {'apelido': PROIBIDO})
    erro, log = rodar(cog._rebaixar(p, ['Dono'], MEMBRO, AMIGO))
    checar(erro == '' and p.roles == [AMIGO] and not log.count('Forbidden'),
           'sem poder mudar o apelido (dono do servidor), o cargo muda mesmo assim')
    p = Pessoa(1, '[NM] Queda', {'apelido': RuntimeError('caiu')})
    erro, log = rodar(cog._rebaixar(p, ['Queda'], MEMBRO, AMIGO))
    checar(erro == '' and p.roles == [AMIGO] and 'caiu' in log, f'apelido que falha por outro motivo aparece no log ({log.strip()})')
    zerados.clear()
    p = Pessoa(1, '[NM] Chefe', {'por': PROIBIDO})
    erro, log = rodar(cog._rebaixar(p, ['Chefe'], MEMBRO, AMIGO))
    checar('acima' in erro and p.roles == [MEMBRO] and 'Sem permissao' in log, f'sem permissão: nada muda, e diz o que fazer ({erro})')
    # Falhar no meio deixava a pessoa sem cargo nenhum, e as voltas seguintes não consertavam (V3-15).
    p = Pessoa(1, '[NM] Azar', {'tirar': RuntimeError('caiu')})
    erro, log = rodar(cog._rebaixar(p, ['Azar'], MEMBRO, AMIGO))
    checar(erro and 'caiu' in log and MEMBRO in p.roles, f'falha no meio: continua com o Membro, e a volta seguinte tenta de novo ({erro})')
    checar(zerados == [], 'e as faltas ficam')
    p.erro = {}
    erro, log = rodar(cog._rebaixar(p, ['Azar'], MEMBRO, AMIGO))
    checar(erro == '' and MEMBRO not in p.roles and AMIGO in p.roles, 'na volta seguinte, sai')
    zerados.clear()

    print('\n-- o que vai no resumo (o resto está em test_quem_falta_ligar.py)')
    config['channel_logs'] = '5'
    pessoa, outra = Pessoa(7, '[NM] Nome 🏹'), Pessoa(8, '[NM] Tempesta')
    resumo = ap.quem_falta_ligar([pessoa, outra], MEMBRO, {'tmpasta': 'Tmpasta'}, {}, [(pessoa, 'Nome 🏹')],
                                 [(outra, 'Tempesta', 'Tmpasta')])
    texto, chaves = ap._texto_do_resumo(resumo, set())
    checar(len(resumo) == 1 and '<@7>' in texto and '**Tempesta**' in texto and '**Tmpasta**' in texto and len(chaves) == 2,
           f'os dois problemas de apelido, cada um uma vez só ({len(resumo)} seção, {len(chaves)} casos)')
    checar(ap.quem_falta_ligar([], MEMBRO, {}, {}) == [], 'sem caso, sem resumo')

    print('\n-- quem reaparece na 2a busca')
    canais[5] = Canal()
    gente = [Pessoa(i, f'[NM] P{i}') for i in range(1, 4)]
    cands = {1: ['P1 🏹', 'P1'], 2: ['P2'], 3: ['P3']}
    ficam, _ = rodar(cog._tirar_quem_reapareceu(guild, gente, cands, {'p1': 'P1', 'zz': 'Zz'}))
    checar([m.id for m in ficam] == [2, 3] and zerados == ['1'], f'sai da fila com a falta zerada ({zerados})')
    checar(len(canais[5].recebeu) == 1 and 'P1' in canais[5].recebeu[0][0], 'e o canal de logs fica sabendo')
    ficam, _ = rodar(cog._tirar_quem_reapareceu(guild, gente, cands, None))
    checar(ficam == gente and len(canais[5].recebeu) == 1, 'API sem resposta: ninguém reapareceu')

    print('\n-- a confirmação antes de mexer em cargo')
    for nome, lista, oficial, vale in (('lista inteira', 20, 20, True), ('API não respondeu', None, 20, False),
                                       ('lista curta demais', 3, 20, False), ('lista pela metade', 12, 20, False)):
        canais[5] = Canal()
        lista = None if lista is None else {str(i): str(i) for i in range(lista)}
        ok, _ = rodar(cog._confirmacao_vale(guild, 2, lista, oficial))
        checar(ok is vale and bool(canais[5].recebeu) is (not vale), f'{nome}: {"vale" if vale else "não vale, e avisa"}')

    print('\n-- o anúncio de quem saiu')
    canais.update({5: Canal(), 6: Canal()})
    muitos = [(Pessoa(i, 'x'), f'P{i}') for i in range(17)]
    rodar(cog._anunciar_saidas(guild, muitos))
    e = canais[5].recebeu[0][1]
    checar('**17**' in e.description and len(e.fields) == 16 and 'E mais 2' in e.fields[-1].value,
           f'15 nomes e "E mais 2" ({len(e.fields)} campos)')
    config['channel_saidas_membros'] = '6'
    rodar(cog._anunciar_saidas(guild, muitos[:1]))
    checar(len(canais[6].recebeu) == 1 and len(canais[5].recebeu) == 1, 'com canal de saídas configurado, vai para ele')

    print('\n-- o ciclo inteiro, com e sem o Discord deixar tirar o cargo')
    NOMES = ('Aguia', 'Bravo', 'Cedro', 'Delta', 'Eclipse', 'Falcao', 'Granito', 'Harpia', 'Imperio', 'Jaguar', 'Kraken', 'Lobo')
    lista = {n.lower(): n for n in NOMES}
    cog._get_guild, cog._get_albion_guild_id = (lambda: guild), (lambda: 'g')
    cog._get_guild_members_albion, cog._get_contagem_oficial = (lambda g: lista), (lambda g: len(lista))
    ficam = [Pessoa(i, f'[NM] {n}') for i, n in enumerate(NOMES, 1)]
    for erro, disse in (({'tirar': PROIBIDO}, 'Sem permissao para alterar'), ({}, 'Membro removido')):
        guild.members = [*ficam, Pessoa(99, '[NM] Zefiro', erro)]
        _, log = rodar(cog._um_ciclo())
        # O ciclo antigo escrevia "Todos ok" logo depois de não conseguir tirar o cargo.
        checar(disse in log and 'Todos ok' not in log, f'saiu da guild: o log diz "{disse}", e não "Todos ok" ({log.strip()[-90:]!r})')
        avisou = [e.description for _, e, _ in canais[5].recebeu if e and '<@99>' in (e.description or '')]
        checar(bool(avisou) is bool(erro), f'e quem não perdeu o cargo por falha vai para o resumo ({len(avisou)})')
        config.pop(ap.FALTA_LIGAR, None)
        canais[5] = Canal()
    guild.members = ficam
    _, log = rodar(cog._um_ciclo())
    checar('Todos ok (12 com [NM] checados)' in log, f'ninguém saiu: aí sim, "Todos ok" ({log.strip()[-60:]!r})')

    print('\n-- cargo que falta no servidor')
    for falta in (MEMBRO, AMIGO):
        r, log = rodar(asyncio.sleep(0, cog._cargos(types.SimpleNamespace(roles=[x for x in (MEMBRO, AMIGO) if x is not falta]))))
        checar(r is None, f'sem {falta.name}: não roda')
    checar(cog._cargos(guild) == (MEMBRO, AMIGO), 'com os dois: segue')

    linhas = {n: len(inspect.getsource(getattr(ap.AutoPurgeCog, n)).splitlines()) for n in PARTES}
    maior = max(linhas, key=linhas.get)
    checar(linhas[maior] <= 60, f'nenhuma parte passa de 60 linhas ({maior} tem {linhas[maior]}; era uma só, com 295)')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: cada parte do auto-purge faz a sua')
