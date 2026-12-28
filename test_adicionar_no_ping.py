"""/adicionar_no_ping: o puxador coloca outra pessoa num slot do evento (26/12/2026).

Até aqui só a própria pessoa entrava, digitando o número no tópico. Discord e banco de
mentira; o comando roda de verdade. Uso:  python test_adicionar_no_ping.py
"""
import asyncio
import json
import pathlib
import sys
import types
from datetime import datetime, timedelta, timezone

import discord

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import database
import scheduled_events as SE

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


# ── Banco e Discord de mentira ───────────────────────────────────────────────
NOMES = ['Tank', 'Queda Santa', 'Bastião Carrinho', 'Caça-espíritos']
EVENTO = {'id': 7, 'title': 'CTA', 'created_by': 'puxador.conta', 'status': 'waiting', 'thread_id': '50',
          'slots': json.dumps([{'name': n} for n in NOMES])}
vagas = {}              # slot -> (discord_id, nome, quando entrou)
ordem = []              # o que aconteceu, na ordem
estado = {}


class BancoCaiu(Exception):
    pass


async def run_db(fn, *a, **kw):
    ordem.append('banco')
    if estado.get('sem_banco') or (estado.get('cai_depois') and fn is database.get_player_slot):
        raise BancoCaiu('conexao caiu')
    return fn(*a, **kw)


def assign_slot(ev, slot, did, nome):
    if estado.get('nao_grava'):
        return 'erro'
    if any(v[0] == did for v in vagas.values()):
        return 'has_slot'
    if slot in vagas:
        return 'already_taken'
    vagas[slot] = (did, nome, datetime.now(timezone.utc))
    return 'ok'


def unassign_slot(ev, slot, did):
    if slot in vagas and vagas[slot][0] == did:
        del vagas[slot]
        return True
    return False


database.run_db = run_db
database.assign_slot, database.unassign_slot = assign_slot, unassign_slot
database.get_slot_owner = lambda ev, slot: vagas[slot][0] if slot in vagas else None
database.get_player_slot = lambda ev, did: None if estado.get('nao_acha_slot') else next(
    (s for s, v in vagas.items() if v[0] == did), None)
database.get_slot_assignments = lambda ev: [{'slot_number': s, 'discord_id': d, 'username': n, 'assigned_at': str(q)}
                                            for s, (d, n, q) in sorted(vagas.items())]
database.get_scheduled_event_by_thread = lambda t: EVENTO if t == '50' and not estado.get('encerrado') else None
database.get_scheduled_event_by_thread_any_status = lambda t: EVENTO if t == '50' else None
database.reivindicar_evento = lambda ev, de, para: True
database.get_scheduled_event, database.ultima_renumeracao = lambda ev: EVENTO, lambda ev: None


class Pessoa:
    def __init__(self, uid, apelido, conta=None, gere=False, bot=False):
        self.id, self.display_name, self.name = uid, apelido, conta or f'conta{uid}'
        self.gere, self.bot, self.roles = gere, bot, []


SE.can_manage_events = lambda m: m.gere
PUXADOR = Pessoa(10, '[NM] Ana', gere=True)
BIA, CAIO = Pessoa(20, '[NM] Bia'), Pessoa(30, '[NM] Caio')


class Topico(discord.Thread):
    __slots__ = ('enviadas', 'historico')

    def __init__(self, tid=50, historico=()):
        self.id, self.enviadas, self.historico = tid, [], historico

    async def send(self, texto=None, **kw):
        if estado.get('topico_recusa'):
            raise discord.Forbidden(types.SimpleNamespace(status=403, reason='Forbidden'), 'sem permissao')
        self.enviadas.append((texto, kw))

    def history(self, limit=1000, oldest_first=True, after=None):
        async def gen():
            for quem, texto, quando in self.historico:
                yield types.SimpleNamespace(author=quem, content=texto, created_at=quando)
        return gen()


cog = SE.ScheduledEventsCog.__new__(SE.ScheduledEventsCog)
paineis = []


async def redesenhar(event_id):
    paineis.append(event_id)

cog._update_embed = redesenhar


def usar(quem, pessoa, slot, topico=None):
    """Usa o comando. Devolve o que a pessoa que usou leu, se foi só para ela, e o tópico."""
    topico = topico or Topico()
    lido = []
    ordem.clear()
    paineis.clear()

    async def defer(ephemeral=False):
        ordem.append('pensando' if ephemeral else 'pensando para todos')

    async def responder(texto, ephemeral=False, **kw):
        lido.append((texto, ephemeral))
    inter = types.SimpleNamespace(user=quem, channel=topico, channel_id=topico.id,
                                  response=types.SimpleNamespace(defer=defer, send_message=responder),
                                  followup=types.SimpleNamespace(send=responder))
    asyncio.run(SE.ScheduledEventsCog.adicionar_no_ping.callback(cog, inter, pessoa, slot))
    checar(len(lido) == 1 and lido[0][1], f'uma resposta, só para quem usou ({lido})')
    texto = (lido or [('', False)])[0][0]
    if not texto.startswith('✅'):
        checar(not paineis and not getattr(topico, 'enviadas', ()), 'recusa não escreve no tópico nem redesenha o painel')
    return texto, topico


def sugerir(texto, tid=50):
    inter = types.SimpleNamespace(channel_id=tid)
    return [(c.value, c.name) for c in asyncio.run(SE.ScheduledEventsCog._slot_autocomplete(cog, inter, texto))]


print('\n-- 1. o puxador coloca a Bia no slot 2')
texto, topico = usar(PUXADOR, BIA, '2')
checar(vagas.get(2, ())[:2] == ('20', '[NM] Bia') and len(vagas) == 1, f'a Bia ficou no slot 2 ({vagas})')
checar(ordem[:1] == ['pensando'], f'segura a resposta antes de ir ao banco ({ordem[:2]})')
checar(paineis == [7], f'o painel foi redesenhado ({paineis})')
checar(texto.startswith('✅') and 'Bia' in texto and '**2**' in texto, f'quem usou lê que deu certo ({texto!r})')
aviso, kw = (topico.enviadas or [('', {})])[0]
checar(len(topico.enviadas) == 1 and all(t in aviso for t in ('<@20>', '**2**', 'Queda Santa', '[NM] Ana', '`-2`')),
       f'o tópico diz quem entrou, onde, quem colocou e como sair ({aviso!r})')
mencoes = kw['allowed_mentions'].to_dict() if kw else {}
checar(mencoes.get('parse') == [] and mencoes.get('users') == [20], f'e só a Bia é avisada ({mencoes})')

print('\n-- 2. quem pode: quem gere eventos ou criou este; apelido igual não vale')
vagas.clear()
usar(Pessoa(11, '[NM] Duda', conta='puxador.conta'), BIA, '1')
checar(1 in vagas, 'quem criou o evento coloca, mesmo sem o cargo')
vagas.clear()
for quem in (CAIO, Pessoa(12, 'puxador.conta')):
    texto, _ = usar(quem, BIA, '1')
    checar(not vagas and texto == SE.SO_PUXADOR, f'{quem.display_name}: recusado ({texto!r})')

print('\n-- 3. slot ocupado, pessoa já inscrita, slot que não existe e bot')
vagas[2] = ('20', '[NM] Bia', datetime.now(timezone.utc))
texto, _ = usar(PUXADOR, BIA, '3')
checar(list(vagas) == [2] and 'slot **2**' in texto and '`-2`' in texto, f'já inscrita: fica onde está, e diz como trocar ({texto!r})')
for caso in ('cai_depois', 'nao_acha_slot'):
    estado[caso] = True
    texto, _ = usar(PUXADOR, BIA, '3')
    estado.clear()
    checar(list(vagas) == [2] and 'outro slot' in texto and 'lista do evento' in texto, f'sem saber em qual ela está: diz onde ver ({texto!r})')
texto, _ = usar(PUXADOR, CAIO, '2')
checar(vagas[2][0] == '20' and 'ocupado' in texto, f'ocupado: ninguém perde a vaga ({texto!r})')
for errado in ('0', '5', '-1', 'queda', ''):
    texto, _ = usar(PUXADOR, CAIO, errado)
    checar(list(vagas) == [2] and '1 a 4' in texto, f'slot {errado!r}: diz quais existem ({texto!r})')
texto, _ = usar(PUXADOR, Pessoa(40, 'KOBRA', bot=True), '1')
checar(list(vagas) == [2] and texto.startswith('❌'), f'bot não entra ({texto!r})')

print('\n-- 4. fora do evento, evento encerrado e banco fora do ar')
vagas.clear()
texto, _ = usar(PUXADOR, BIA, '1', types.SimpleNamespace(id=1))
checar('tópico do evento' in texto, f'fora de um tópico ({texto!r})')
texto, _ = usar(PUXADOR, BIA, '1', Topico(99))
checar('não é de nenhum evento' in texto, f'num tópico qualquer ({texto!r})')
estado['encerrado'] = True
texto, _ = usar(PUXADOR, BIA, '1')
checar('encerradas' in texto, f'evento encerrado ({texto!r})')
estado.clear()
estado['sem_banco'] = True
texto, _ = usar(PUXADOR, BIA, '1')
checar('banco' in texto and 'evento' not in texto, f'banco fora na leitura ({texto!r})')
checar(sugerir('') == [], 'e a lista de sugestões vem vazia, sem erro')
estado.clear()
estado['nao_grava'] = True
texto, _ = usar(PUXADOR, BIA, '1')
checar('banco' in texto and 'ocupado' not in texto, f'banco fora ao gravar não vira "ocupado" ({texto!r})')
estado.clear()
checar(not vagas, f'e ninguém entrou em nada disso ({vagas})')

print('\n-- 5. o tópico recusou o aviso: a pessoa fica no slot e o painel mostra')
estado['topico_recusa'] = True
texto, _ = usar(PUXADOR, BIA, '4')
estado.clear()
checar(4 in vagas and paineis == [7] and 'não consegui avisar' in texto, f'quem usou fica sabendo ({texto!r})')

print('\n-- 6. as sugestões: só slot livre, pelo número ou pelo nome')
vagas.clear()
vagas[1] = ('30', '[NM] Caio', datetime.now(timezone.utc))
checar(SE.ScheduledEventsCog.adicionar_no_ping.get_parameter('slot').autocomplete, 'o campo slot tem sugestões')
checar(sugerir('') == [('2', '2. Queda Santa'), ('3', '3. Bastião Carrinho'), ('4', '4. Caça-espíritos')],
       f'sem digitar nada: os livres, na ordem ({sugerir("")})')
for digitado, espera in (('queda', ['2']), ('bastiao', ['3']), ('caca espiritos', ['4']), ('3', ['3']), ('tank', []), ('zzz', [])):
    checar([v for v, _ in sugerir(digitado)] == espera, f'digitando {digitado!r}: {espera} ({sugerir(digitado)})')
checar(sugerir('', tid=99) == [], 'num tópico qualquer não sugere nada')
curtos, EVENTO['slots'] = EVENTO['slots'], json.dumps([{'name': 'x' * 200}] + [{}] * 69)
vagas.clear()
muitas = sugerir('')
checar(len(muitas) == 25 and max(len(n) for _, n in muitas) <= 100 and muitas[1] == ('2', '2. Slot 2'),
       f'ZvZ de 70: cabe no limite do Discord, e slot sem nome aparece ({len(muitas)}, {muitas[1:2]})')
EVENTO['slots'] = curtos

print('\n-- 7. reabrir o evento não tira quem o puxador colocou')
# O comando não deixa número no tópico: relendo o histórico, uma saída antiga tirava a pessoa
# e nada a colocava de volta.
hoje = datetime.now(timezone.utc)


def ha(minutos):
    return hoje - timedelta(minutes=minutos)


vagas.clear()
vagas.update({2: ('20', '[NM] Bia', ha(30)), 3: ('30', '[NM] Caio', ha(30)), 4: ('50', '[NM] Duda', ha(30))})
staff = Pessoa(60, '[NM] Edu', gere=True)
historico = [
    (staff, '2', ha(60)), (staff, '-2', ha(55)),        # a staff saiu do 2 antes de a Bia ser colocada nele
    (staff, '-3 <@30>', ha(50)),                        # e tirou o Caio do 3, para o puxador colocar de novo
    (Pessoa(50, '[NM] Duda'), '-4', ha(5)),             # esta saiu depois, com o evento fechado
]
topico = Topico(historico=historico)
cog.bot = types.SimpleNamespace(get_channel=lambda i: topico)
asyncio.run(cog._reopen_event(EVENTO))
checar(vagas.get(2, ())[:1] == ('20',), f'saída da staff, mais velha que a entrada da Bia, não tira a Bia ({vagas})')
checar(vagas.get(3, ())[:1] == ('30',), 'nem a remoção antiga do Caio, que voltou depois')
checar(4 not in vagas, 'saída escrita depois da entrada continua valendo')

print()
if falhas:
    print(f'{len(falhas)} FALHA(S)')
    sys.exit(1)
print('tudo ok')
