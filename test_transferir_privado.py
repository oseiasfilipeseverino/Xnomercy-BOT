"""/transferir_saldo: a conversa é privada e a prata só sai depois do clique.

24/11/2026: o comando fazia defer() PÚBLICO e depois mandava o erro com ephemeral=True. No
Discord, o 1º followup herda o defer: o ephemeral era ignorado e "❌ Saldo insuficiente. Você
tem X" aparecia pro canal inteiro. O anúncio de sucesso também levava "Seu saldo agora" de quem
transferiu.

22/12/2026: a prata saía no Enter, sem volta. Agora o bot pergunta antes, só para quem usou o
comando, e é o clique que transfere: uma vez só, com o saldo conferido de novo pelo banco.

Executa o comando e os botões com Discord e banco de mentira. A view é a do discord.py, e o
clique entra pelo mesmo caminho que a biblioteca usa (_dispatch_item). O caso com banco de
verdade está no test_transferir_real.py.
Uso:  python test_transferir_privado.py
"""
import asyncio
import contextlib
import io
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import discord

import bank
from view_utils import JA_RESOLVIDO

ERRO = '❌ Erro ao transferir. Nada foi alterado no seu saldo — tente de novo.'
# No clique, a rede pode cair com a gravação já feita: aí "nada foi alterado" seria mentira.
ERRO_NO_CLIQUE = '❌ Não consegui confirmar a transferência. Antes de tentar de novo, veja no `/extrato` se a prata saiu.'
SEM_SALDO = ('❌ Saldo insuficiente. Você tem **{}** e tentou transferir **1,000,000 prata**. '
             'Tente um valor menor.')


NAO_VEIO = object()


def editar(msg, content, view, embed):
    """Edição sem `view` deixa os botões onde estão; só `view=None` tira. O embed, igual."""
    msg.texto = content
    if embed is not NAO_VEIO:
        msg.embed = embed
    if view is not NAO_VEIO:
        msg.view = view


class Comando:
    """A interação do /transferir_saldo. Igual ao Discord: o 1º followup depois do defer edita o
    "pensando..." e herda a visibilidade dele."""

    def __init__(self, user):
        self.user, self.guild = user, None
        self.response = self.followup = self
        self.respondido = self.defer_privado = self.edicao_quebrada = False
        self.msgs = []          # a 1ª é a resposta original
        self.view = None        # a view que a biblioteca guarda para os cliques

    def is_done(self):
        return self.respondido

    async def _guardar(self, texto, embed, view, privada):
        await asyncio.sleep(0)
        self.respondido, self.view = True, view or self.view
        self.msgs.append(types.SimpleNamespace(texto=texto, embed=embed, view=view, privada=privada))

    async def send_message(self, content=None, *, embed=None, view=None, ephemeral=False):
        assert not self.respondido, 'respondeu duas vezes'
        await self._guardar(content, embed, view, ephemeral)

    async def defer(self, ephemeral=False, thinking=False):
        assert not self.respondido, 'defer depois de responder'
        self.respondido, self.defer_privado = True, ephemeral

    async def send(self, content=None, *, embed=None, view=None, ephemeral=False):
        assert self.respondido, 'followup antes de responder'
        await self._guardar(content, embed, view, ephemeral if self.msgs else self.defer_privado)

    async def edit_original_response(self, *, content=None, view=NAO_VEIO, embed=NAO_VEIO):
        await asyncio.sleep(0)
        if self.edicao_quebrada:
            raise OSError('Discord fora do ar')
        editar(self.msgs[0], content, view, embed)


class Clique:
    """Um clique na mensagem privada. A resposta vem uma vez só, e em até 3 segundos."""

    def __init__(self, comando, vencido=False):
        self.user, self.guild, self.data = comando.user, None, {}
        self.msg, self.vencido, self.respondido = comando.msgs[0], vencido, False
        self.recebeu, self.publicas = [], []
        self.response, self.followup = self, types.SimpleNamespace(send=self._followup)

    def is_done(self):
        return self.respondido

    async def _responder(self):
        await asyncio.sleep(0)
        assert not self.respondido, 'respondeu duas vezes ao mesmo clique'
        if self.vencido:
            raise discord.NotFound(types.SimpleNamespace(status=404, reason='Not Found'), 'Unknown interaction')
        self.respondido = True

    async def edit_message(self, *, content=None, view=NAO_VEIO, embed=NAO_VEIO):
        await self._responder()
        editar(self.msg, content, view, embed)

    async def defer(self, **kw):
        await self._responder()

    async def send_message(self, content=None, *, ephemeral=False):
        await self._responder()
        (self.recebeu if ephemeral else self.publicas).append(content)

    async def _followup(self, content=None, *, embed=None, ephemeral=False):
        (self.recebeu if ephemeral else self.publicas).append(content)


class Cena:
    """Um /transferir_saldo inteiro: a Ana (1) manda 1 milhão para a Bia (2)."""

    def __init__(self, saldo=5_000_000, quebra=()):
        self.saldo = {'1': saldo, '2': 0}
        self.quebra = set(quebra)       # funções do banco que falham
        self.pagos, self.logs, self.dms, self.cliques = [], [], [], []
        self.pagou_sem_responder = False
        self.ana, self.bia = self.membro(1, 'Ana'), self.membro(2, 'Bia')

    def membro(self, i, nome, bot=False):
        async def dm(content=None, *, embed=None):
            self.dms.append((i, embed.description))
        return types.SimpleNamespace(id=i, bot=bot, display_name=nome, mention=f'<@{i}>', send=dm,
                                     display_avatar=types.SimpleNamespace(url='http://x'))

    async def run_db(self, fn, *a):
        await asyncio.sleep(0)
        nome = fn.__name__
        if nome in self.quebra:
            raise RuntimeError('banco fora')
        if nome == 'transfer_balance':
            de, _, para, _, valor, _ = a
            self.pagos.append(a)
            self.pagou_sem_responder = not any(c.respondido or c.vencido for c in self.cliques)
            if self.saldo[de] < valor:
                return False, None
            self.saldo[de] -= valor
            self.saldo[para] += valor
            return True, float(self.saldo[de])
        if nome == 'get_player_balance':
            return float(self.saldo[a[0]])
        if nome == 'get_player_balance_display':
            return True, float(self.saldo[a[0]])
        return bank.fmt(self.saldo[a[0]])       # fmt_saldo

    async def _log(self, guild, texto):
        self.logs.append(texto)

    async def usar(self, valor='1.000.000', motivo='', para=None, membro=True):
        bank.is_member = lambda u: membro
        bank.database.run_db, bank._log = self.run_db, self._log
        self.cmd = Comando(self.ana)
        await bank.BankCog.transferir_saldo.callback(bank.BankCog(None), self.cmd, para or self.bia, valor, motivo)
        return self

    async def clicar(self, *rotulos, vencido=False):
        """Clica nos botões, todos ao mesmo tempo."""
        novos = [Clique(self.cmd, vencido) for _ in rotulos]
        self.cliques += novos
        if self.cmd.view:
            for rotulo, c in zip(rotulos, novos):
                self.cmd.view._dispatch_item(next(b for b in self.cmd.view.children if rotulo in b.label), c)
        await assentar()
        return novos

    async def esperar_o_prazo(self):
        """O prazo da biblioteca, só que curto."""
        if self.cmd.view:
            self.cmd.view.timeout = 0.05
            self.cmd.view._start_listening_from_store(types.SimpleNamespace(remove_view=lambda v: None))
        await assentar()

    # ── o que cada um vê ──
    @property
    def tela(self):
        """A mensagem privada de quem usou o comando."""
        return self.cmd.msgs[0].texto or ''

    @property
    def botoes(self):
        return [b.label for b in self.cmd.msgs[0].view.children] if self.cmd.msgs[0].view else []

    @property
    def canal(self):
        """O que o canal inteiro vê, venha de onde vier."""
        return [m for m in self.cmd.msgs if not m.privada] + [p for c in self.cliques for p in c.publicas]

    @property
    def nada_saiu(self):
        """Ninguém foi pago nem avisado."""
        return (self.saldo['2'], self.canal, self.logs, self.dms) == (0, [], [], [])


async def assentar():
    for _ in range(50):
        outras = asyncio.all_tasks() - {asyncio.current_task()}
        if not outras:
            return
        await asyncio.wait(outras, timeout=1)


def rodar(cenario):
    """Roda o cenário com a saída de erro guardada (os erros de propósito poluiriam o log)."""
    with contextlib.redirect_stderr(io.StringIO()):
        return asyncio.run(cenario())


print('\n-- a pergunta vem antes, e só para quem usou o comando')


async def pergunta():
    return await Cena().usar()

c = rodar(pergunta)
checar(not c.pagos and c.nada_saiu, f'nada sai antes do clique ({len(c.pagos)} transferência(s), {len(c.canal)} no canal, '
                                    f'{len(c.logs)} no log, {len(c.dms)} DM)')
checar(len(c.cmd.msgs) == 1 and c.cmd.msgs[0].privada, 'uma mensagem só, privada')
checar(all(t in c.tela for t in ('1,000,000 prata', '<@2>', 'Bia', '4,000,000 prata', 'na hora')),
       f'diz quanto, para quem, quanto sobra e que sai na hora ({c.tela!r})')
checar(len(c.botoes) == 2 and 'Transferir' in c.botoes[0] and 'Cancelar' in c.botoes[1], f'dois botões ({c.botoes})')
checar(c.cmd.view is not None and c.cmd.view.timeout == 120, 'o prazo é de 2 minutos')

print('\n-- um clique')


async def um_clique():
    cena = await Cena().usar(motivo='poção ' * 1000)
    cena.antes = cena.nada_saiu
    await cena.clicar('Transferir')
    return cena

c = rodar(um_clique)
checar(c.antes and len(c.pagos) == 1 and c.saldo == {'1': 4_000_000, '2': 1_000_000},
       f'transfere uma vez, no clique ({len(c.pagos)}, {c.saldo})')
checar(not c.pagou_sem_responder, 'responde o clique antes de ir ao banco (o Discord desiste em 3 s)')
checar(c.tela == '✅ Transferiu **1,000,000 prata** para <@2>. Seu saldo agora: **4,000,000 prata**.' and not c.botoes,
       f'quem transferiu vê o saldo novo, em privado e sem botões ({c.tela!r})')
checar(len(c.canal) == 1 and c.canal[0] in c.cmd.msgs and c.canal[0].texto == '<@2>',
       f'o canal vê o anúncio, com a menção de quem recebeu, pela interação do comando ({c.canal})')
anuncio = ' '.join(f'{f.name} {f.value}' for m in c.canal if m.embed for f in m.embed.fields)
checar('1,000,000 prata' in anuncio and '4,000,000' not in anuncio and 'saldo' not in anuncio.lower(),
       f'o anúncio mostra o valor e não mostra o saldo de ninguém ({anuncio[:60]!r}...)')
checar(len(c.logs) == 1 and 'Ana' in c.logs[0] and 'Bia' in c.logs[0], f'o log sai uma vez ({len(c.logs)})')
checar(len(c.dms) == 1 and c.dms[0][0] == 2 and '1,000,000 prata' in c.dms[0][1], f'a DM vai para quem recebeu ({len(c.dms)})')
checar(c.pagos and len(c.pagos[0][5]) == 150 and len(c.canal[0].embed.fields[-1].value) <= 1024,
       'motivo enorme é cortado antes de a prata sair')

print('\n-- cliques repetidos')


async def dois_juntos():
    cena = await Cena().usar()
    cena.juntos = await cena.clicar('Transferir', 'Transferir')
    return cena

c = rodar(dois_juntos)
checar(len(c.pagos) == 1 and c.saldo['2'] == 1_000_000, f'dois cliques juntos transferem uma vez ({len(c.pagos)})')
checar([x.recebeu for x in c.juntos] == [[], [JA_RESOLVIDO]] and len(c.canal) == 1,
       f'o segundo é avisado, só para ele ({[x.recebeu for x in c.juntos]})')


async def clique_atrasado():
    cena = await Cena().usar()
    await cena.clicar('Transferir')
    cena.atrasado = (await cena.clicar('Transferir'))[0]
    return cena

c = rodar(clique_atrasado)
checar(len(c.pagos) == 1 and c.atrasado.recebeu == [JA_RESOLVIDO] and 'Transferiu' in c.tela,
       f'clique atrasado não repete, e o resultado continua na tela ({len(c.pagos)}, {c.atrasado.recebeu})')

print('\n-- cancelar e deixar passar o prazo')


async def cancelar():
    cena = await Cena().usar()
    cena.perguntou = bool(cena.botoes)
    await cena.clicar('Cancelar')
    cena.depois = (await cena.clicar('Transferir'))[0]
    return cena

c = rodar(cancelar)
checar(c.perguntou and not c.pagos and c.nada_saiu, f'cancelar não transfere ({len(c.pagos)})')
checar('nada foi transferido' in c.tela.lower() and not c.botoes, f'a mensagem diz isso, sem botões ({c.tela!r})')
checar(c.depois.recebeu == [JA_RESOLVIDO], 'e clicar em transferir depois de cancelar não vale')


async def cancelar_e_transferir():
    cena = await Cena().usar()
    await cena.clicar('Cancelar', 'Transferir')
    return cena

c = rodar(cancelar_e_transferir)
checar(not c.pagos and 'nada foi transferido' in c.tela.lower(), 'cancelar e transferir juntos: vale o primeiro')


async def prazo():
    cena = await Cena().usar()
    cena.perguntou = bool(cena.botoes)
    await cena.esperar_o_prazo()
    return cena

c = rodar(prazo)
checar(c.perguntou and not c.pagos and c.nada_saiu, f'o prazo não transfere ({len(c.pagos)})')
checar('nada foi transferido' in c.tela.lower() and 'de novo' in c.tela and not c.botoes,
       f'a mensagem diz isso e o que fazer, sem botões ({c.tela!r})')


async def prazo_depois_de_transferir():
    cena = await Cena().usar()
    await cena.clicar('Transferir')
    await cena.esperar_o_prazo()
    return cena

c = rodar(prazo_depois_de_transferir)
checar(len(c.pagos) == 1 and 'Transferiu' in c.tela, f'o prazo não troca o resultado de quem já transferiu ({c.tela!r})')


async def prazo_e_clique_juntos():
    cena = await Cena().usar()
    v = cena.cmd.view
    if v:
        clique = Clique(cena.cmd)
        cena.cliques.append(clique)
        await asyncio.gather(v.on_timeout(), v._scheduled_task(v.children[0], clique))
    return cena

c = rodar(prazo_e_clique_juntos)
checar(not c.pagos and 'nada foi transferido' in c.tela.lower(),
       f'clique no instante em que o prazo acaba: disse que nada saiu, e nada saiu ({len(c.pagos)}, {c.tela!r})')

print('\n-- quem decide é o banco, no clique')


async def saldo_caiu():
    cena = await Cena().usar()
    cena.perguntou = bool(cena.botoes)
    cena.saldo['1'] = 400_000
    await cena.clicar('Transferir')
    return cena

c = rodar(saldo_caiu)
checar(c.perguntou and len(c.pagos) == 1 and c.saldo['1'] == 400_000 and c.nada_saiu,
       'o saldo caiu entre a pergunta e o clique: recusado, sem anúncio, log nem DM')
checar(c.tela == SEM_SALDO.format('400,000 prata') and not c.botoes, f'com o texto de sempre ({c.tela!r})')


async def erro_no_clique():
    cena = await Cena(quebra=['transfer_balance']).usar()
    cena.perguntou = bool(cena.botoes)
    await cena.clicar('Transferir')
    cena.depois = (await cena.clicar('Transferir'))[0]
    return cena

c = rodar(erro_no_clique)
checar(c.perguntou and c.tela == ERRO_NO_CLIQUE and c.nada_saiu, f'o banco caiu no clique: manda conferir antes de tentar de novo ({c.tela!r})')
checar(not c.botoes and c.depois.recebeu == [JA_RESOLVIDO], 'o botão não fica vivo')

print('\n-- o Discord falha no meio')


async def clique_vencido(rotulo):
    cena = await Cena().usar()
    cena.perguntou = bool(cena.botoes)
    await cena.clicar(rotulo, vencido=True)
    return cena

c = rodar(lambda: clique_vencido('Transferir'))
checar(c.perguntou and len(c.pagos) == 1 and 'Transferiu' in c.tela and not c.botoes and len(c.canal) == 1,
       f'a resposta do clique falhou: transfere uma vez e o resultado aparece assim mesmo ({len(c.pagos)}, {c.tela!r})')
c = rodar(lambda: clique_vencido('Cancelar'))
checar(c.perguntou and not c.pagos and 'nada foi transferido' in c.tela.lower() and not c.botoes,
       f'idem no cancelar ({c.tela!r})')


async def tela_travada():
    cena = await Cena().usar()
    cena.perguntou, cena.cmd.edicao_quebrada = bool(cena.botoes), True
    await cena.clicar('Transferir')
    return cena

c = rodar(tela_travada)
checar(c.perguntou and (len(c.pagos), len(c.canal), len(c.logs), len(c.dms)) == (1, 1, 1, 1),
       f'a prata saiu e o resultado não apareceu: o anúncio, o log e a DM saem ({len(c.pagos)}, {len(c.canal)}, '
       f'{len(c.logs)}, {len(c.dms)})')
checar(not any('inesperado' in m for x in c.cliques for m in x.recebeu), 'e não aparece "erro inesperado" depois de a prata sair')

print('\n-- recusas antes da pergunta, privadas e com o texto de sempre')
casos = [
    ('não é membro', dict(membro=False),
     '❌ Só membros da guild podem transferir prata. Se você é membro, peça para a staff conferir seu cargo.'),
    ('para si mesmo', dict(para=Cena().membro(1, 'Ana')), '❌ Você não pode transferir para si mesmo. Escolha outra pessoa.'),
    ('para um bot', dict(para=Cena().membro(3, 'Robô', bot=True)), '❌ Não dá pra transferir para um bot. Escolha um player.'),
    ('valor que dá pra ler de dois jeitos', dict(valor='1,5'), bank.VALOR_INVALIDO),
    ('zero', dict(valor='0'), '❌ O valor precisa ser de pelo menos 1 prata. Confira e tente de novo.'),
]
for nome, uso, texto in casos:
    c = rodar(lambda: Cena().usar(**uso))
    checar([(m.texto, m.privada, m.view) for m in c.cmd.msgs] == [(texto, True, None)] and not c.pagos and c.nada_saiu,
           f'{nome} ({[(m.texto, m.privada) for m in c.cmd.msgs]})')

c = rodar(lambda: Cena(saldo=400_000).usar())
checar([(m.texto, m.privada, m.view) for m in c.cmd.msgs] == [(SEM_SALDO.format('400,000 prata'), True, None)],
       f'saldo insuficiente ({c.tela!r})')
checar(not c.pagos and c.nada_saiu, f'saldo insuficiente nem pergunta nem tenta transferir ({len(c.pagos)})')

c = rodar(lambda: Cena(quebra=['get_player_balance', 'transfer_balance']).usar())
checar([(m.texto, m.privada, m.view) for m in c.cmd.msgs] == [(ERRO, True, None)] and c.nada_saiu,
       f'banco fora do ar antes da pergunta: avisa, só para quem pediu ({c.tela!r})')


async def tudo():
    cena = await Cena(saldo=1_000_000).usar()
    await cena.clicar('Transferir')
    return cena

c = rodar(tudo)
checar(c.saldo == {'1': 0, '2': 1_000_000} and '**0 prata**' in c.tela, f'dá para transferir o saldo inteiro ({c.saldo})')

print('\n-- /pagar_saldo e /zerar_saldo também perguntam antes (28/12)')


class CenaPagar(Cena):
    """A Ana (1), líder, paga a Bia (2), o Caio (3) e a Duda (4), ou zera os três."""

    def __init__(self, bia=5_000_000, caio=300_000, duda=0, quebra=()):
        super().__init__(quebra=quebra)
        self.saldo = {'2': bia, '3': caio, '4': duda}
        self.alvos = [self.bia, self.membro(3, 'Caio'), self.membro(4, 'Duda')]
        self.debitos = []

    async def run_db(self, fn, *a):
        if fn.__name__ == '_resolve_members':
            return self.alvos, ['Fulano']
        if fn.__name__ != 'debit_player_balance':
            return await super().run_db(fn, *a)
        await asyncio.sleep(0)
        did, _, valor, extrato = a
        if self.saldo[did] < valor:
            return None
        self.saldo[did] -= valor
        self.debitos.append((did, valor, *extrato))
        return float(self.saldo[did])

    async def usar(self, comando, *args):
        bank.is_financial = lambda u: True
        bank.database.run_db, bank._log = self.run_db, self._log
        self.cmd = Comando(self.ana)
        await getattr(bank.BankCog, comando).callback(bank.BankCog(None), self.cmd, '@todos', *args)
        return self

    @staticmethod
    def ler(msg):
        e = msg.embed
        return ' '.join([msg.texto or ''] + ([e.title or '', e.description or ''] + [f'{f.name} {f.value}' for f in e.fields] if e else []))

    @property
    def nada(self):
        return (self.debitos, self.canal, self.logs, self.dms) == ([], [], [], [])


async def pagar(botao=None, antes=None, **kw):
    cena = await CenaPagar(**kw).usar('pagar_saldo', '200.000', 'poções')
    cena.nada_antes, cena.pergunta, cena.perguntou = cena.nada, cena.ler(cena.cmd.msgs[0]), list(cena.botoes)
    cena.saldo.update(antes or {})
    if botao:
        await cena.clicar(*botao)
    return cena


async def zerar(botao=None, antes=None, **kw):
    cena = await CenaPagar(**kw).usar('zerar_saldo')
    cena.nada_antes, cena.pergunta, cena.perguntou = cena.nada, cena.ler(cena.cmd.msgs[0]), list(cena.botoes)
    cena.saldo.update(antes or {})
    if botao:
        await cena.clicar(*botao)
    return cena

c = rodar(pagar)
checar(c.nada_antes and c.cmd.msgs[0].privada and len(c.cmd.msgs) == 1, 'pagar: nada sai antes do clique, e só o líder vê a pergunta')
checar(all(t in c.pergunta for t in ('Bia', '200,000 prata', '4,800,000 prata', 'Caio', '100,000 prata', '400,000 prata', 'poções')),
       f'pagar: mostra quem recebe, com quanto fica, o total e o motivo ({c.pergunta!r})')
checar('Duda' in c.pergunta and 'Fulano' in c.pergunta, 'pagar: e quem não tem saldo ou não foi achado')
checar(len(c.perguntou) == 2 and 'Pagar' in c.perguntou[0] and 'Cancelar' in c.perguntou[1], f'pagar: dois botões ({c.perguntou})')
c = rodar(lambda: pagar(['Pagar', 'Pagar']))
checar(c.debitos == [('2', 200_000, 'payment', 'poções', 'Ana'), ('3', 200_000, 'payment', 'poções', 'Ana')],
       f'pagar: no clique, uma vez cada, mesmo com dois cliques ({c.debitos})')
checar(len(c.canal) == 1 and 'Bia' in c.ler(c.canal[0]) and 'Caio' in c.ler(c.canal[0]) and len(c.logs) == 1
       and [d[0] for d in c.dms] == [2, 3], f'pagar: um anúncio no canal, um log e uma DM para cada ({len(c.canal)}, {len(c.logs)}, {c.dms})')
checar('Duda' in c.ler(c.canal[0]) if c.canal else False, 'pagar: o anúncio diz quem ficou de fora')
checar(not c.botoes and c.cmd.msgs[0].embed is None and '400,000 prata' in c.tela, f'pagar: a pergunta vira o resultado ({c.tela!r})')
c = rodar(lambda: pagar(['Cancelar']))
checar(c.nada and 'ninguém foi pago' in c.tela.lower() and not c.botoes, f'pagar: cancelar não paga ({c.tela!r})')
c = rodar(lambda: pagar(['Pagar'], antes={'3': 100}))
checar([d[0] for d in c.debitos] == ['2'] and c.saldo['3'] == 100 and 'Caio' in c.ler(c.canal[0]),
       f'pagar: o saldo caiu depois da pergunta: esse não é pago, e o anúncio diz ({c.debitos})')
c = rodar(lambda: pagar(bia=0, caio=5))
checar(c.nada and not c.perguntou and c.cmd.msgs[0].privada and 'Caio' in c.pergunta, f'pagar: ninguém tem saldo: não pergunta à toa ({c.pergunta!r})')

c = rodar(zerar)
checar(c.nada_antes and c.cmd.msgs[0].privada and len(c.perguntou) == 2 and 'Zerar' in c.perguntou[0],
       f'zerar: pergunta antes, só para o líder ({c.perguntou})')
checar(all(t in c.pergunta for t in ('Bia', '5,000,000 prata', 'Caio', '300,000 prata', '5,300,000 prata')),
       f'zerar: mostra o saldo de cada um e o total ({c.pergunta!r})')
c = rodar(lambda: zerar(['Zerar'], antes={'2': 6_000_000}))
checar(c.saldo == {'2': 1_000_000, '3': 0, '4': 0}, f'zerar: a prata que entrou depois da pergunta fica ({c.saldo})')
checar([(d[0], d[1], d[2], d[4]) for d in c.debitos] == [('2', 5_000_000, 'withdrawal', 'Ana'), ('3', 300_000, 'withdrawal', 'Ana')],
       f'zerar: sai o que a pergunta mostrou, com o nome de quem zerou ({c.debitos})')
checar(len(c.canal) == 1 and '1,000,000 prata' in c.ler(c.canal[0]) and [d[0] for d in c.dms] == [2, 3],
       f'zerar: o anúncio mostra com quanto cada um ficou, e a DM vai para quem recebeu ({c.dms})')
c = rodar(lambda: zerar(bia=0, caio=0))
checar(c.nada and not c.perguntou and c.cmd.msgs[0].privada, f'zerar: todo mundo já está em zero: não pergunta à toa ({c.pergunta!r})')
for nome, uso in (('pagar', pagar), ('zerar', zerar)):
    c = rodar(lambda: uso(quebra=['get_player_balance']))
    checar(c.nada and not c.perguntou and c.cmd.msgs[0].privada and 'tente de novo' in c.pergunta.lower(),
           f'{nome}: banco fora ao ler os saldos: nada sai, e diz o que fazer ({c.pergunta!r})')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: /transferir_saldo pergunta antes, transfere uma vez só e não expõe saldo')
