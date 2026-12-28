"""Recusa e erro só para quem usou o comando (UX-1, revisão de dezembro).

Depois de um defer público, a 1ª mensagem do followup edita o "pensando..." e fica
com a visibilidade do defer: o Discord ignora o ephemeral dela ("the ephemeral flag
will be ignored, and the value you provided in the initial defer response will be
preserved"). Por isso "❌ Sem permissão." do /simular_evento saía para o canal todo.

A Interacao daqui imita essa regra. Cada comando roda de verdade, com banco de
mentira: a recusa e o erro chegam só para quem pediu; o resultado que é da guild
(saldo, simulação, preço, conferência pública) continua público. Decisão de 20/12:
o saldo continua público.
Uso:  python test_respostas_privadas.py
"""
import asyncio
import contextlib
import io
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))

import discord

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


class Interacao:
    """Imita o Discord: depois do defer, a 1ª mensagem do followup edita o
    "pensando..." e fica com a visibilidade do defer, seja qual for o ephemeral dela.
    Com a resposta original apagada antes, o followup sai como mensagem nova, com o
    ephemeral pedido."""

    def __init__(self, **campos):
        self.mensagens = []            # (texto ou embed, pública?)
        self.pendente = False          # "pensando..." esperando a 1ª mensagem
        self.defer_publico = None      # None = não houve defer
        self.apagou_original = 0
        self.falha_ao_apagar = False
        it = self

        class Resposta:
            feito = False

            def is_done(self):
                return self.feito

            async def defer(self, ephemeral=False, thinking=False):
                assert not self.feito, 'defer depois de responder'
                self.feito = True
                it.defer_publico, it.pendente = not ephemeral, True

            async def send_message(self, content=None, *, embed=None, ephemeral=False, **kw):
                assert not self.feito, 'send_message depois de responder'
                self.feito = True
                it.mensagens.append((content if content is not None else embed, not ephemeral))

        class Followup:
            async def send(self, content=None, *, embed=None, ephemeral=False, **kw):
                if it.pendente:                # edita o "pensando...": o ephemeral é ignorado
                    publica, it.pendente = it.defer_publico, False
                else:
                    publica = not ephemeral
                it.mensagens.append((content if content is not None else embed, publica))

        self.response, self.followup = Resposta(), Followup()
        for k, v in campos.items():
            setattr(self, k, v)

    async def delete_original_response(self):
        if self.falha_ao_apagar:
            raise discord.HTTPException(types.SimpleNamespace(status=500, reason='erro'), 'falhou')
        self.apagou_original += 1
        self.pendente = False


def membro(id_=9, nome='Fulano'):
    return types.SimpleNamespace(id=id_, display_name=nome, mention=f'<@{id_}>', roles=[],
                                 display_avatar=types.SimpleNamespace(url='https://x/a.png'))


def so_privadas(it, rotulo):
    """Chegou pelo menos uma mensagem e nenhuma foi para o canal."""
    checar(it.mensagens and not any(pub for _, pub in it.mensagens),
           f'{rotulo}: só quem pediu vê ({[(str(m)[:50], "PÚBLICA" if p else "privada") for m, p in it.mensagens]})')


def publica_com_embed(it, rotulo):
    checar(len(it.mensagens) == 1 and isinstance(it.mensagens[0][0], discord.Embed) and it.mensagens[0][1],
           f'{rotulo}: o resultado continua público ({[(type(m).__name__, p) for m, p in it.mensagens]})')


def rodar(coro):
    """Roda o comando com a saída de erro guardada (os erros de propósito poluiriam o log)."""
    with contextlib.redirect_stderr(io.StringIO()):
        return asyncio.run(coro)


# ── banco de mentira ──────────────────────────────────────────────────────────
import database

banco = {}


async def run_db(fn, *a, **k):
    r = banco.get(getattr(fn, '__name__', ''))
    if isinstance(r, Exception):
        raise r
    return r(*a, **k) if callable(r) else r

database.run_db = run_db


async def nada(*a, **k):
    return None


# ── o auxiliar ────────────────────────────────────────────────────────────────
print('-- discord_utils.so_para_quem_pediu')
import discord_utils as du


async def defer_e(it, texto):
    await it.response.defer()
    await du.so_para_quem_pediu(it, texto)

checar(hasattr(du, 'so_para_quem_pediu'), 'existe discord_utils.so_para_quem_pediu')
if hasattr(du, 'so_para_quem_pediu'):
    it = Interacao()
    rodar(du.so_para_quem_pediu(it, 'recusa'))
    checar(it.mensagens == [('recusa', False)] and it.defer_publico is None, 'sem defer: responde só para quem pediu')
    it = Interacao()
    rodar(defer_e(it, 'erro'))
    checar(it.mensagens == [('erro', False)] and it.apagou_original == 1,
           'depois do defer público: apaga o "pensando..." e manda só para quem pediu')
    it = Interacao(falha_ao_apagar=True)
    rodar(defer_e(it, 'erro'))
    checar([m for m, _ in it.mensagens] == ['erro'], 'sem conseguir apagar, a mensagem ainda chega (não some)')

# ── /simular_evento ───────────────────────────────────────────────────────────
print('\n-- /simular_evento')
import events

events._log = nada
cog_ev = events.EventsCog.__new__(events.EventsCog)
EVENTO = {'id': 3, 'title': 'Gank', 'status': 'active', 'channel_id': '50'}
PARTS = [{'discord_id': '1', 'username': 'A', 'share': 100}, {'discord_id': '2', 'username': 'B', 'share': 100}]


def simular(pode=True, evento=EVENTO, parts=PARTS, valor='10000000', reparo='2000000'):
    events.can_manage_events = events.is_staff_up = lambda u: pode
    banco.clear()
    banco.update(get_event_by_channel=evento, get_event_participants=lambda *a: [dict(p) for p in parts],
                 get_config=lambda k, *a: {'guild_tax': '10', 'vendor_tax': '5'}[k])
    it = Interacao(user=membro(), channel_id=50, guild=types.SimpleNamespace(id=1))
    rodar(events.EventsCog.simular.callback(cog_ev, it, valor, reparo))
    return it

it = simular(pode=False)
so_privadas(it, 'sem permissão')
checar(it.defer_publico is None, 'sem permissão: recusa antes do defer (nem aparece "pensando..." no canal)')
it = simular(valor='abc')
so_privadas(it, 'valor que não é número')
checar(it.defer_publico is None, 'valor errado: recusa antes do defer')
so_privadas(simular(valor='0'), 'loot zero')
so_privadas(simular(evento=None), 'canal que não é de evento')
so_privadas(simular(parts=[]), 'evento sem participantes')
publica_com_embed(simular(), 'simulação')

# ── /meu-saldo e /saldos ──────────────────────────────────────────────────────
print('\n-- /meu-saldo e /saldos')
import bank
import permissions

cog_bank = bank.BankCog.__new__(bank.BankCog)


def meu_saldo(saldo):
    banco.clear()
    banco.update(get_player_balance=saldo, get_player_rank=3)
    it = Interacao(user=membro())
    rodar(bank.BankCog.meu_saldo.callback(cog_bank, it))
    return it

so_privadas(meu_saldo(RuntimeError('banco fora')), '/meu-saldo com o banco fora')
publica_com_embed(meu_saldo(1000.0), '/meu-saldo')


def saldo_membro():
    bank.is_financial = lambda u: True
    banco.clear()
    banco.update(get_player_balance=1000.0, get_player_rank=3)
    it = Interacao(user=membro())
    rodar(bank.BankCog.saldo_membro.callback(cog_bank, it, membro(7, 'Beltrano')))
    return it

# UX-11: tela de saldo diz "player", como a lista de saldos e a ajuda.
for it, rotulo in ((meu_saldo(1000.0), '/meu-saldo'), (saldo_membro(), '/saldo_membro')):
    e = it.mensagens[0][0]
    nomes = [e.title] + [f.name for f in e.fields]
    checar('Player' in nomes and not any('Membro' in n for n in nomes), f'{rotulo}: a tela diz "Player" ({nomes})')

permissions.has_permission = lambda u, p: True
banco.clear()
banco.update(get_all_balances=[])
it = Interacao(user=membro())
rodar(bank.BankCog.saldos.callback(cog_bank, it))
so_privadas(it, '/saldos sem nenhum saldo')

# ── /pagar_saldo (o mesmo aviso de lote do /adicionar_saldo e do /zerar_saldo) ──
print('\n-- /pagar_saldo')
bank.is_financial = lambda u: True
bank._log = nada
pago = membro(7, 'Beltrano')


def pagar(saldo):
    banco.clear()
    banco.update(_resolve_members=([pago], []), get_player_balance=saldo)
    it = Interacao(user=membro(), guild=types.SimpleNamespace(id=1))
    rodar(bank.BankCog.pagar_saldo.callback(cog_bank, it, '<@7>', '1000', 'teste'))
    return it

so_privadas(pagar(10.0), 'saldo insuficiente para todos')
so_privadas(pagar(5000.0), 'a pergunta antes de pagar')
so_privadas(pagar(RuntimeError('banco fora')), 'banco fora ao ler os saldos (ninguém foi pago)')

# ── /preco ────────────────────────────────────────────────────────────────────
print('\n-- /preco')
import market

cog_mk = market.MarketCog.__new__(market.MarketCog)


def preco(achou, precos):
    banco.clear()
    banco.update(_search_items=achou, _get_prices=precos)
    it = Interacao(user=membro())
    rodar(market.MarketCog.preco.callback(cog_mk, it, 'espada'))
    return it

so_privadas(preco([], []), 'item que não existe')
so_privadas(preco([('T4_MAIN_SWORD', 'Espada Larga', 4)], []), 'item sem preço nas últimas 24h')
publica_com_embed(preco([('T4_MAIN_SWORD', 'Espada Larga', 4)], [('Caerleon', 1, 1000, 900, '2026-12-20')]), 'preço')

# ── /conferencia publico:sim ──────────────────────────────────────────────────
print('\n-- /conferencia publico:sim')
import scheduled_events as se

cog_se = se.ScheduledEventsCog.__new__(se.ScheduledEventsCog)
topico = object.__new__(discord.Thread)        # o comando só roda dentro de tópico
topico.id = 4


def conferencia(evento):
    banco.clear()
    banco.update(get_scheduled_event_by_thread_any_status=evento, get_slot_assignments=[])
    it = Interacao(user=membro(), channel=topico)
    rodar(se.ScheduledEventsCog.conferencia.callback(cog_se, it, True))
    return it

so_privadas(conferencia(None), 'tópico que não é de evento')
so_privadas(conferencia(RuntimeError('banco fora')), 'banco fora')
publica_com_embed(conferencia({'id': 1, 'title': 'CTA', 'slots': '[{"name":"Tank"}]', 'status': 'waiting'}),
                  'conferência pública')

# ── trava para comando novo ───────────────────────────────────────────────────
print('\n-- o código')
import ast

AQUI = pathlib.Path(__file__).parent
achados, defers_publicos = [], 0
for f in sorted(AQUI.glob('*.py')):
    if f.name.startswith('test_'):
        continue
    for fn in ast.walk(ast.parse(f.read_text(encoding='utf-8'))):
        if not isinstance(fn, ast.AsyncFunctionDef):
            continue
        chamadas = sorted((n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)),
                          key=lambda n: n.lineno)
        defer = next((c for c in chamadas if c.func.attr == 'defer'
                      and isinstance(c.func.value, ast.Attribute) and c.func.value.attr == 'response'
                      and not any(k.arg == 'ephemeral' and ast.unparse(k.value) == 'True' for k in c.keywords)), None)
        if defer is None:
            continue
        defers_publicos += 1
        for c in chamadas:
            if (c.lineno > defer.lineno and c.func.attr == 'send' and isinstance(c.func.value, ast.Attribute)
                    and c.func.value.attr == 'followup'
                    and any(k.arg == 'ephemeral' and ast.unparse(k.value) == 'True' for k in c.keywords)):
                achados.append(f'{f.name}:{c.lineno} {fn.name}')
checar(defers_publicos > 5, f'a varredura acha os defer públicos ({defers_publicos})')
checar(not achados, f'nenhum followup "ephemeral" depois de defer público; use so_para_quem_pediu ({achados[:4]})')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: recusa e erro só para quem pediu')
