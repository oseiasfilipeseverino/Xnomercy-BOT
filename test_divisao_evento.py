"""O que o /simular_evento mostra é o que o /depositar_evento paga (QUA-03, revisão de dezembro).

Os dois comandos repetiam a mesma conta (taxas, reparo, peso de cada um). Se um dia mudassem uma
e esquecessem a outra, a simulação mostraria um valor e o depósito pagaria outro. Agora a conta
é uma só: calcular_divisao.

Roda os dois comandos, o clique em Aprovar e o Aprovar depois de um restart (que refaz a divisão
pelo valor gravado), com Discord e banco de mentira. Os valores esperados foram feitos à mão.
Uso:  python test_divisao_evento.py
"""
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


import database
import events

SEIS = ['📦 Valor Total', '🏛️ Taxa Guild', '🛒 Taxa Vendedor', '🔧 Reparo', '✅ Valor Líquido', '👥 Participantes']
banco = {}


async def run_db(fn, *a):
    nome = fn.__name__
    if nome in ('get_event', 'get_event_by_channel'):
        return dict(banco['evento'])
    if nome == 'get_event_participants':
        return [dict(p) for p in banco['parts']]
    if nome == 'get_config':
        return {'guild_tax': banco['taxas'][0], 'vendor_tax': banco['taxas'][1], 'channel_financeiro': '99'}.get(a[0], '')
    if nome == 'deposit_event':
        # As colunas são FLOAT no Postgres: é daí que a aprovação refaz a conta depois de um restart.
        banco['evento'].update(status='pending', total_value=float(a[1]), repair_value=float(a[2]), net_value=float(a[3]))
        return True
    if nome == 'credit_event_participants':
        banco['creditos'].append(a[2])
        return None
    return nome == 'approve_event'


async def nada(*a, **k):
    return None

database.run_db = run_db
events._log = nada
events.can_manage_events = events.is_staff_up = events.is_financial = lambda u: True


class Canal:
    def __init__(self):
        self.enviados = []

    async def send(self, content=None, *, embed=None, view=None, **k):
        self.enviados.append(types.SimpleNamespace(texto=content, embed=embed, view=view))


class Inter:
    """Serve de comando e de clique."""

    def __init__(self, mensagem=None):
        self.financeiro, self.followup, self.message, self.channel_id = Canal(), Canal(), mensagem, 50
        self.user = types.SimpleNamespace(id=9, display_name='Puxador')
        self.guild = types.SimpleNamespace(get_channel=lambda i: self.financeiro if i == 99 else None,
                                           get_member=lambda i: None)
        self.response, self.feito = self, False

    def is_done(self):
        return self.feito

    async def defer(self, **k):
        self.feito = True

    async def delete_original_response(self):
        pass


def lido(embed):
    """(os 6 números do topo, {pessoa: (peso, prata)}) como aparecem na mensagem."""
    topo = [(f.name, f.value, f.inline) for f in embed.fields if f.name in SEIS]
    lista = ' '.join(f.value for f in embed.fields if f.name not in SEIS)
    return topo, {d: (int(p), int(v.replace(',', ''))) for d, p, v in
                  re.findall(r'<@(\d+)> \((\d+)%\) → \*\*([\d,]+) prata\*\*', lista)}


async def rodar(loot, reparo, taxas, pesos):
    """Simula, deposita e aprova duas vezes: com a view do depósito e com a view de um bot que reiniciou."""
    cog = events.EventsCog.__new__(events.EventsCog)
    banco.update(taxas=taxas, creditos=[], evento={'id': 7, 'title': 'Gank', 'status': 'active', 'channel_id': None},
                 parts=[{'discord_id': str(i), 'username': f'P{i}', 'share': p} for i, p in enumerate(pesos, 1)])
    sim, dep = Inter(), Inter()
    await cog.simular.callback(cog, sim, loot, reparo)
    await cog.depositar.callback(cog, dep, loot, reparo)
    if not dep.financeiro.enviados:
        return types.SimpleNamespace(sim=sim, dep=dep)
    post = dep.financeiro.enviados[0]
    titulo = post.embed.title
    for view in (post.view, events.ApproveDepositView()):
        embed = types.SimpleNamespace(title=titulo, color=None, set_footer=lambda **k: None)
        await view.aprovar.callback(Inter(types.SimpleNamespace(embeds=[embed], edit=nada)))
    return types.SimpleNamespace(sim=sim, dep=dep, simulado=sim.followup.enviados[0].embed, depositado=post.embed,
                                 net=banco['evento']['net_value'], creditos=banco['creditos'])


print('\n-- a conta é uma só')
checar(hasattr(events, 'calcular_divisao'), 'existe events.calcular_divisao')
if hasattr(events, 'calcular_divisao'):
    de_verdade = events.calcular_divisao
    events.calcular_divisao = lambda *a: (77.0, {'1': 55, '2': 22}, [('📦 Valor Total', 'trocado')], ['• linha trocada'])
    r = asyncio.run(rodar('1000', '0', ('10', '5'), [100, 100]))
    for nome, e in (('/simular_evento', r.simulado), ('/depositar_evento', r.depositado)):
        checar([f.value.strip() for f in e.fields] == ['trocado', '• linha trocada'], f'{nome} mostra o que ela devolve')
    checar(r.net == 77.0 and r.creditos[0] == [('1', 'P1', 55), ('2', 'P2', 22)],
           f'/depositar_evento grava e paga o que ela devolve ({r.net}, {r.creditos[0]})')
    events.calcular_divisao = de_verdade

CASOS = [
    # (nome, loot, reparo, taxas, pesos, os 6 números, prata de cada um)
    ('conta redonda, com reparo', '10.000.000', '2.000.000', ('10', '5'), [100, 100],
     ['10,000,000 prata', '-800,000 (10.0%)', '-400,000 (5.0%)', '-2,000,000 prata', '6,800,000 prata', '2'],
     [3_400_000, 3_400_000]),
    ('a sobra da divisão não é paga', '1.000.000', '0', ('10', '5'), [100, 100, 100],
     ['1,000,000 prata', '-100,000 (10.0%)', '-50,000 (5.0%)', '-0 prata', '850,000 prata', '3'],
     [283_333, 283_333, 283_333]),
    ('pesos diferentes e alguém com 0%', '1m', '100k', ('10', '5'), [100, 50, 0],
     ['1,000,000 prata', '-90,000 (10.0%)', '-45,000 (5.0%)', '-100,000 prata', '765,000 prata', '2 (+1 sem %)'],
     [510_000, 255_000, 0]),
    ('taxa quebrada, escrita com vírgula', '1.234.567', '234.567', ('10,5', '5'), [100, 75, 25],
     ['1,234,567 prata', '-105,000 (10.5%)', '-50,000 (5.0%)', '-234,567 prata', '845,000 prata', '3'],
     [422_500, 316_875, 105_625]),
    ('líquido com fração', '1.000.001', '0', ('10', '5'), [100],
     ['1,000,001 prata', '-100,000 (10.0%)', '-50,000 (5.0%)', '-0 prata', '850,001 prata', '1'],
     [850_000]),
    ('todo mundo com 0%', '1.000.000', '0', ('10', '5'), [0, 0],
     ['1,000,000 prata', '-100,000 (10.0%)', '-50,000 (5.0%)', '-0 prata', '850,000 prata', '0 (+2 sem %)'],
     [0, 0]),
    ('70 pessoas', '70.000.000', '0', ('10', '5'), [100] * 70,
     ['70,000,000 prata', '-7,000,000 (10.0%)', '-3,500,000 (5.0%)', '-0 prata', '59,500,000 prata', '70'],
     [850_000] * 70),
]
for nome, loot, reparo, taxas, pesos, numeros, prata in CASOS:
    print(f'\n-- {nome}')
    r = asyncio.run(rodar(loot, reparo, taxas, pesos))
    topo, pessoas = lido(r.simulado)
    esperado = {str(i): (p, v) for i, (p, v) in enumerate(zip(pesos, prata), 1)}
    checar(topo == [(n, v, True) for n, v in zip(SEIS, numeros)], f'simulação: os 6 números ({[v for _, v, _ in topo]})')
    checar(pessoas == esperado, f'simulação: a prata de cada um ({list(pessoas.values())[:3]})')
    checar(lido(r.depositado) == (topo, pessoas), 'o pedido de aprovação mostra os mesmos números')
    checar(f'{events.fmt(r.net)} prata' == numeros[4], f'o banco grava o líquido mostrado ({r.net})')
    pagos = [(str(i), f'P{i}', v) for i, v in enumerate(prata, 1) if v > 0]
    checar(r.creditos == [pagos, pagos], f'aprovar paga o que foi mostrado, também depois de um restart '
                                         f'({[c[:3] for c in r.creditos]})')
    checar(sum(prata) <= r.net < sum(prata) + max(1, len(pesos)) or not sum(prata),
           f'a divisão não paga mais do que o líquido ({sum(prata)} de {r.net})')

print('\n-- não sobra prata')
r = asyncio.run(rodar('1.000.000', '1.000.000', ('10', '5'), [100]))
checar([m.texto for m in r.sim.followup.enviados] == [events.SEM_LIQUIDO], 'a simulação recusa')
checar([m.texto for m in r.dep.followup.enviados] == [events.SEM_LIQUIDO] and not r.dep.financeiro.enviados
       and banco['evento']['status'] == 'active', 'o depósito também, sem marcar o evento')

print('\n-- cada comando continua com a sua cara')
r = asyncio.run(rodar('1.000.000', '0', ('10', '5'), [100]))
checar((r.simulado.title, r.simulado.footer.text, r.simulado.fields[6].name)
       == ('📊 Simulação — Evento #0007 — Gank', 'Use /depositar_evento para enviar para aprovação', '💰 Distribuição Proporcional'),
       f'simulação ({r.simulado.title!r})')
checar((r.depositado.title, r.depositado.description, r.depositado.fields[6].name)
       == ('⏳ Aprovação Pendente — Evento #0007', '**Gank** | Puxador: Puxador', '💰 Distribuição'),
       f'depósito ({r.depositado.title!r}, {r.depositado.description!r})')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: simulação, depósito e pagamento saem da mesma conta')
