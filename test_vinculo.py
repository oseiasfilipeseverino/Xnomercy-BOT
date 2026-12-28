"""Quem é quem vem do registro, não do apelido (SEG-12 e BUG-E2, revisão de dezembro).

Quatro lugares achavam a pessoa pelo apelido, que muda e se repete: a advertência (a DM do
"Lobo" ia para o "[NM] Lobo Mau"), o botão do /conferir_amigos, a conferência da morte no
regear e o "-13 @" dos eventos. Sem vínculo no registro, o bot pergunta em vez de escolher.

Executa as funções de verdade com Discord e banco de mentira. O SQL do vínculo está no
test_vinculo_real.py.  Uso:  python test_vinculo.py
"""
import asyncio
import json
import pathlib
import sys
import types
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import advertencias as AD
import albion_register as AR
import auto_purge as AP
import database
import permissions
import regear as R
import scheduled_events as SE

vinculos = {}      # discord_id -> personagem


async def run_db(fn, *a, **kw):
    return fn(*a, **kw)


def ler_vinculos():
    return dict(vinculos)


database.run_db = run_db
database.personagens_vinculados = ler_vinculos
database.get_config = lambda *a, **kw: ''
permissions.is_financial = AD.is_financial = lambda u: True


class Pessoa:
    def __init__(self, i, nick, name=None, cargos=()):
        self.id, self.nick, self.display_name, self.name = i, nick, nick, name or f'conta{i}'
        self.bot, self.roles, self.mention, self.dms = False, list(cargos), f'<@{i}>', []

    async def send(self, texto, **kw):
        self.dms.append(texto)

    async def add_roles(self, cargo, **kw):
        self.roles.append(cargo)

    async def remove_roles(self, cargo, **kw):
        self.roles.remove(cargo)

    async def edit(self, nick=None, **kw):
        self.nick = self.display_name = nick


class Inter:
    """Interação de comando ou de clique; guarda o que foi respondido."""
    def __init__(self, guild, valor=None):
        self.guild, self.respostas = guild, []
        self.data = {'values': [valor]}
        self.user = Pessoa(999, 'Lider')
        self.channel = types.SimpleNamespace(send=self._send)
        self.channel_id = 1
        self.followup = types.SimpleNamespace(send=self._send)
        self.response = types.SimpleNamespace(defer=self._nada, send_message=self._send)
        self.edit_original_response = self._nada

    async def _nada(self, *a, **kw):
        pass

    async def _send(self, texto=None, **kw):
        self.respostas.append((texto or getattr(kw.get('embed'), 'description', ''), kw))

    @property
    def texto(self):
        return '\n'.join(t or '' for t, _ in self.respostas)

    @property
    def views(self):
        return [kw['view'] for _, kw in self.respostas if kw.get('view')]


def servidor(*pessoas, cargos=()):
    return types.SimpleNamespace(members=list(pessoas), roles=list(cargos), id=1,
                                 get_channel=lambda i: None,
                                 get_member=lambda i: next((p for p in pessoas if p.id == i), None))


def secao(titulo, fn):
    print(f'\n-- {titulo}')
    vinculos.clear()
    try:
        r = fn()
        if asyncio.iscoroutine(r):
            asyncio.run(r)
    except Exception as e:
        checar(False, f'{titulo}: levantou {e!r}')


# ── 1. Advertência ───────────────────────────────────────────────────────────
faltas = []        # [player, discord_id]


def conta(player):
    return sum(f[0].lower() == player.lower() for f in faltas)


def registrar(player, discord_id, motivo, autor):
    faltas.append([player, discord_id])
    return conta(player)


def passar_para(nick, player, discord_id):
    linha = next(f for f in reversed(faltas) if f[0].lower() == nick.lower() and not f[1])
    linha[:] = [player, discord_id]
    return conta(player)


async def sem_pausa(s):
    pass


AD._registrar, AD._passar_para = registrar, passar_para
AD.asyncio = types.SimpleNamespace(sleep=sem_pausa)
cog_ad = AD.AdvertenciasCog(None)


def lista_de(inter, nick):
    """A lista de escolha que pergunta quem é esse nick."""
    return next((c for v in inter.views for c in v.children if nick in (c.placeholder or '')), None)


async def advertencia():
    faltas.clear()
    lobo_mau, ana = Pessoa(1, '[NM] Lobo Mau'), Pessoa(2, '[NM] Aninha 🏹')
    bia1, bia2 = Pessoa(3, '[NM] Bia'), Pessoa(4, 'Bia')
    guild = servidor(lobo_mau, ana, bia1, bia2)
    vinculos.update({'1': 'LoboMau', '2': 'Ana'})
    faltas.append(['LoboMau', '1'])

    i = Inter(guild)
    await AD.AdvertenciasCog.advertencia.callback(cog_ad, i, 'Lobo, ana Bia Ninguem', 'faltou')
    checar(not lobo_mau.dms, '"Lobo" não manda DM para o "[NM] Lobo Mau" (BUG-E2)')
    checar(len(ana.dms) == 1, 'quem tem vínculo recebe, mesmo com outro nome no apelido')
    checar(not bia1.dms and not bia2.dms, 'dois com o mesmo apelido: nenhum recebe sem perguntar')
    checar(len(faltas) == 5, f'as 4 faltas são gravadas mesmo assim ({faltas})')
    checar('Não achei no Discord (1): Ninguem' in i.texto, f'sem candidato, diz que não achou ({i.texto!r})')

    lobo, bia = lista_de(i, 'Lobo'), lista_de(i, 'Bia')
    checar(lobo and [o.value for o in lobo.options] == ['1'], 'pergunta quem é o Lobo, com o Lobo Mau na lista')
    checar(bia and sorted(o.value for o in bia.options) == ['3', '4'], 'pergunta qual das duas é a Bia')
    if not (lobo and bia):
        return
    checar('LoboMau' in (lobo.options[0].description or ''), 'a lista mostra o personagem que o registro tem')
    clique = Inter(guild, '4')
    await bia.callback(clique)
    checar(len(bia2.dms) == 1 and '1 de 3' in bia2.dms[0] and not bia1.dms, 'só a escolhida recebe a DM')
    checar('Bia' in clique.texto and 'DM enviada' in clique.texto, f'e a resposta diz o que foi feito ({clique.texto!r})')
    await bia.callback(Inter(guild, '4'))
    checar(len(bia2.dms) == 1, 'dois cliques, uma DM só')
    await lobo.callback(Inter(guild, '1'))
    checar(faltas[1] == ['LoboMau', '1'] and '2 de 3' in lobo_mau.dms[0],
           f'a falta vai para a contagem do personagem escolhido ({faltas[1]})')


async def advertencia_fila():
    faltas.clear()
    bia1, bia2 = Pessoa(3, '[NM] Bia'), Pessoa(4, 'Bia')
    fechados = []
    AD.config.get_home_guild = lambda bot: servidor(bia1, bia2)
    AD._criar_tabelas = lambda: None
    AD._tirar_da_fila = lambda: (7, {'Bia': ''}, 'faltou', 'fila', [])
    AD._fechar_pedido = lambda i, resumo: fechados.append(resumo)
    await AD.AdvertenciasCog.checar_fila.coro(cog_ad)
    checar(not bia1.dms and not bia2.dms, 'na fila ninguém responde: não manda para nenhuma das duas')
    checar(fechados and 'NÃO enviada' in fechados[0] and 'Bia (1/3)' in fechados[0],
           f'e o resumo do pedido diz quem ficou sem DM ({fechados})')


async def advertencia_banco_fora():
    faltas.clear()
    ana = Pessoa(2, '[NM] Ana')

    def caiu():
        raise RuntimeError('banco fora')
    database.personagens_vinculados = caiu
    try:
        await cog_ad.aplicar(servidor(ana), ['Ana'], 'faltou', 'x')
        levantou = False
    except RuntimeError:
        levantou = True
    finally:
        database.personagens_vinculados = ler_vinculos
    checar(levantou and not faltas and not ana.dms, 'sem conseguir ler o registro, não grava nem manda nada')


# ── 2. /conferir_amigos ──────────────────────────────────────────────────────
async def conferir_amigos():
    membro, amigo = types.SimpleNamespace(name='Membro'), types.SimpleNamespace(name='Amigo')
    caio, davi, eva = Pessoa(1, '[AMG] Caio'), Pessoa(2, '[AMG] Davi'), Pessoa(3, '[AMG] Caiozinho')
    amigo.members = [caio, davi, eva]
    vinculos.update({'1': 'Caio', '3': 'EvaReal'})
    na_guild = {n.lower(): n for n in ('Caio', 'Davi', 'EvaReal', 'Outro1', 'Outro2')}
    cog = AP.AutoPurgeCog.__new__(AP.AutoPurgeCog)
    cog._get_albion_guild_id = lambda: 'g'
    cog._get_guild_members_albion = lambda gid: na_guild
    i = Inter(servidor(caio, davi, eva, cargos=[membro, amigo]))
    await AP.AutoPurgeCog.conferir_amigos.callback(cog, i)
    alvos = [(m.id, nome) for m, nome in i.views[0].alvos] if i.views else []
    checar((2, 'Davi') not in alvos, 'apelido de alguém da guild, sem vínculo: o botão não devolve o cargo Membro')
    checar((1, 'Caio') in alvos, 'com vínculo, o botão corrige')
    checar((3, 'EvaReal') in alvos, 'o vínculo vale mais que o apelido')
    checar('<@2>' in i.texto and '/registrar' in i.texto, f'e pede para conferir quem não tem vínculo ({i.texto!r})')


# ── 3. Conferência da morte no regear ────────────────────────────────────────
async def regear():
    agora = datetime.now(timezone.utc)
    item = {'id': 1, 'pedido_id': 7, 'channel_id': '9', 'tentativas': 0, 'criado': agora,
            'itens_json': json.dumps([{'slot': 'main_hand', 'item_id': 'T7_2H_HAMMER'}])}
    morte = {'EventId': 10, 'TimeStamp': (agora - timedelta(hours=1)).isoformat()[:19], 'Killer': {'Name': 'Zeca'},
             'Victim': {'Equipment': {'MainHand': {'Type': 'T7_2H_HAMMER'}}}}
    buscas, gravado = [], []
    R._get_json = lambda url: [morte]
    AR._search_player = lambda nick: buscas.append(nick) or {'Id': 'x', 'Name': nick}
    R.itens_para_conferir = lambda n: [dict(item, id=1, discord_id='5'), dict(item, id=2, discord_id='6')]
    R.mortes_usadas = lambda ids: set()
    R.marcar_conferido = lambda i, eid, info: gravado.append((i, 'conferido')) or True
    R.marcar_conferencia = lambda i, est, mins, tent, aviso: gravado.append((i, est, mins, tent, aviso))

    async def carrinho(canal, pid):
        pass
    R.atualizar_carrinho = carrinho
    vinculos['5'] = 'Ana'
    cog = R.RegearCog.__new__(R.RegearCog)
    guild = servidor(Pessoa(5, '[NM] Bia'), Pessoa(6, '[NM] Caio'))
    cog.bot = types.SimpleNamespace(guilds=[guild], get_channel=lambda i: None)
    await R.RegearCog.conferir_mortes.coro(cog)
    checar(buscas == ['Ana'], f'procura as mortes do personagem do registro, não do apelido ({buscas})')
    checar(gravado[:1] == [(1, 'conferido')], f'e confere a build ({gravado})')
    est, mins, tent, aviso = gravado[1][1:]
    checar(est in ('pendente', 'api_fora', 'aguardando') and mins and tent == 0 and aviso == R.SEM_REGISTRO,
           f'sem vínculo fica para a staff conferir pelo print, diz por quê, e tenta de novo mais tarde ({gravado[1]})')


# ── 4. "-13 @Fulano" nos eventos ─────────────────────────────────────────────
async def eventos():
    evento = {'id': 1, 'created_by': 'puxador.conta'}
    tirados = []
    database.unassign_slot = lambda ev, slot, did: tirados.append(did) or True
    SE.can_manage_events = lambda m: False
    cog = SE.ScheduledEventsCog.__new__(SE.ScheduledEventsCog)

    async def nada(*a, **kw):
        pass
    cog._responder_e_limpar = cog._confirmar = cog._update_embed = nada
    impostor = Pessoa(8, 'puxador.conta', name='outra.conta')
    puxador = Pessoa(9, '[NM] Puxador', name='puxador.conta')

    def msg(quem):
        return types.SimpleNamespace(author=quem, channel=types.SimpleNamespace(send=nada))
    await cog._sair_do_slot(msg(impostor), evento, 13, '8', '111')
    checar(tirados == [], 'trocar o apelido para o nome de quem criou o evento não dá poder de tirar ninguém')
    tirados.clear()
    await cog._sair_do_slot(msg(puxador), evento, 13, '9', '111')
    checar(tirados == ['111'], 'quem criou o evento tira, qualquer que seja o apelido dele')
    tirados.clear()
    await cog._reaplicar_saida(evento, 13, impostor, '111')
    await cog._reaplicar_saida(evento, 13, puxador, '222')
    checar(tirados == ['222'], f'e a mesma regra vale ao reabrir o evento ({tirados})')


# ── 5. O registro grava o vínculo ────────────────────────────────────────────
async def registro():
    membro = types.SimpleNamespace(name='Membro')
    ana, intruso = Pessoa(1, 'Ana'), Pessoa(2, 'Zeca')
    guild = servidor(ana, intruso, cargos=[membro])
    database.vincular_personagem = lambda did, nome: vinculos.update({did: nome})
    ok, _ = await AR._apply_member(ana, guild, 'AnaReal', 'teste')
    checar(ok and vinculos == {'1': 'AnaReal'}, f'registrar grava quem é quem ({vinculos})')

    # A Ana trocou o apelido; pelo apelido o personagem dela parecia livre.
    ana.nick = ana.display_name = '[NM] Aninha'
    AR._search_player = lambda nick: {'Name': 'AnaReal', 'GuildName': AR.GUILD_NAME}
    cog = AR.AlbionRegister.__new__(AR.AlbionRegister)
    i = Inter(guild)
    i.user = intruso
    await AR.AlbionRegister.albion_register.callback(cog, i, 'AnaReal')
    checar(intruso.roles == [] and vinculos == {'1': 'AnaReal'},
           f'personagem vinculado a outra conta não é entregue no auto-registro ({vinculos})')
    checar('outra conta' in i.texto, f'e diz por quê ({i.texto!r})')

    def caiu(*a):
        raise RuntimeError('banco fora')
    database.vincular_personagem = caiu
    ok, _ = await AR._apply_member(intruso, guild, 'Zeca', 'teste')
    checar(ok and membro in intruso.roles, 'falha ao gravar o vínculo não desfaz o registro')


# ── 6. Quem se registrou antes de o vínculo existir ──────────────────────────
async def membros_antigos():
    membro, amigo = types.SimpleNamespace(name='Membro'), types.SimpleNamespace(name='Amigo')
    pessoas = [Pessoa(1, '[NM] Ana 🏹', cargos=[membro]),
               Pessoa(2, '[NM] Lobo Mau', cargos=[membro]),       # "Lobo" existe na guild e não é ele
               Pessoa(3, '[NM] Bia', cargos=[membro]), Pessoa(4, 'bia'),
               Pessoa(5, '[NM] Caio')]                            # sem o cargo Membro
    na_guild = {n.lower(): n for n in ('Ana', 'Lobo', 'Bia', 'Caio', 'Davi')}
    gravados = []
    database.vincular_quem_falta = lambda pares: gravados.extend(pares) or len(pares)
    database.purge_strike_clear = lambda did: None
    database.purge_strike_add = lambda did, nick: 1
    guild = servidor(*pessoas, cargos=[membro, amigo])
    cog = AP.AutoPurgeCog.__new__(AP.AutoPurgeCog)
    cog._get_guild = lambda: guild
    cog._get_albion_guild_id = lambda: 'g'
    cog._get_guild_members_albion = lambda gid: dict(na_guild)
    cog._get_contagem_oficial = lambda gid: len(na_guild)
    await AP.AutoPurgeCog.purge_check_task.coro(cog)
    checar(gravados == [('1', 'Ana')],
           f'só quem tem Membro, apelido igual ao nome da guild e sem outro igual no servidor ({gravados})')


secao('advertência pelo comando', advertencia)
secao('advertência pela fila', advertencia_fila)
secao('advertência com o banco fora', advertencia_banco_fora)
secao('/conferir_amigos', conferir_amigos)
secao('conferência da morte no regear', regear)
secao('"-13 @" nos eventos', eventos)
secao('registro', registro)
secao('membros que já estavam registrados', membros_antigos)

print()
if falhas:
    print(f'{len(falhas)} FALHA(S)')
    sys.exit(1)
print('tudo ok')
