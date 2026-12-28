"""
scheduled_events.py - Eventos agendados com slots
O BOT cria o topico diretamente (on_message funciona corretamente)
Players digitam numero para entrar, negativo para sair
Notificacoes via DM 30min e 15min antes
"""

import cores
import asyncio
import json
import discord
import sys
import textwrap
from discord import app_commands
from discord.ext import commands, tasks
from datetime import datetime, timezone, timedelta

import database
from discord_utils import (SEM_MENCOES, mencoes_do_ping, recusado, cortar, add_lista, sem_derrubar, log_channel,
                           so_para_quem_pediu, BANCO_FORA, DM_FECHADA, LIM_TITULO, LIM_DESCRICAO, LIM_CAMPO)
from permissions import can_manage_events, SO_PUXADOR
import config
import emojis_armas

import re

BRT = timezone(timedelta(hours=-3))

# Nome de tópico no Discord: no máximo 100 caracteres. O site aceita título de
# até 120, e com " -- Inscrições" (14) qualquer título acima de 86 fazia o
# create_thread falhar DEPOIS do ping: o evento voltava pra pending_post e o
# @everyone saía de novo a cada 10s, sem fim (revisão de 29/10, B-01).
LIM_NOME_TOPICO = 100
SUFIXO_TOPICO = " -- Inscrições"
# Teto de pings por evento quando o post falha depois de pingar: a partir daí
# as novas tentativas saem sem ping.
MAX_PINGS_POST = 1
# Post ou exclusão que não vai: recusa do Discord (canal apagado, sem permissão, texto que
# ele não aceita) não se resolve sozinha, e em 1 minuto o bot desiste e avisa quem criou.
# Queda passa: ele insiste por meia hora ou mais. Uma tentativa a cada 10 s.
TENTATIVAS_RECUSADO = 6
TENTATIVAS_FORA = 180
# O nome do tópico só pode mudar 2 vezes em 10 minutos. Na terceira, o discord.py ficaria
# parado até o prazo passar: melhor o nome velho do que a fila presa.
ESPERA_DO_NOME = 20
VAGAS_MUDARAM = "As vagas deste evento acabaram de mudar, e o slot **{}** não existe mais."


def por_que_nao_saiu(erro):
    """(motivo, o que fazer) de um evento que o bot não conseguiu postar."""
    if isinstance(erro, (discord.NotFound, ValueError, TypeError)):
        return 'o canal escolhido não existe mais', 'Crie o evento de novo em outro canal.'
    if isinstance(erro, discord.Forbidden):
        return ('o bot não tem permissão no canal',
                'Dê ao bot permissão de ver o canal, mandar mensagem e criar tópico. '
                'Depois clique em **Reabrir** no evento, na aba Finalizados do site.')
    if recusado(erro):
        return 'o Discord recusou a mensagem', 'Confira o título, a descrição e a imagem, e crie o evento de novo.'
    return ('o Discord ou o banco ficou fora do ar',
            'Quando voltar, clique em **Reabrir** no evento, na aba Finalizados do site.')


def nome_do_topico(titulo):
    return (titulo or "Evento")[:LIM_NOME_TOPICO - len(SUFIXO_TOPICO)] + SUFIXO_TOPICO

# "-13 @Fulano" — digitando, só o negativo aceita alvo. Colocar outra pessoa é pelo
# /adicionar_no_ping, que mostra os slots livres e avisa quem foi colocado.
_SLOT_COM_ALVO = re.compile(r'\s*(-\d+)\s+<@!?(\d+)>\s*')

INSTRUCTIONS = (
    "📋 **Como participar:**\n"
    "> Digite o **número** do slot para entrar (ex: `3`)\n"
    "> Digite o número **negativo** para sair (ex: `-3`)\n"
    "> Cada player pode ter apenas **1 slot**"
)


def parse_slots(slots_json):
    try:
        return json.loads(slots_json)
    except Exception as e:
        print(f'[parse_slots] {e!r}', file=sys.stderr)
        return []


def nomes_dos_slots(event):
    return [s.get("name") or f"Slot {i}" for i, s in enumerate(parse_slots(event["slots"]), 1)]


def quando_entraram(inscritos):
    """{slot: hora em que quem está nele entrou}. O banco guarda essa hora como texto."""
    horas = {}
    for a in inscritos:
        try:
            dt = datetime.fromisoformat(a["assigned_at"])
        except (KeyError, TypeError, ValueError) as e:
            print(f'[reopen] hora de entrada no slot {a.get("slot_number")}: {e!r}', file=sys.stderr)
            continue
        horas[a["slot_number"]] = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return horas


def pode_organizar(event, autor):
    """Quem coloca e tira os outros: quem criou o evento ou quem gere eventos.

    O site grava em created_by o nome de usuário do Discord, que é único. Com o
    apelido (display_name), bastava trocar o seu pelo nome de quem criou o evento
    pra tirar qualquer um (SEG-12, revisão de dezembro)."""
    return (str(event.get("created_by", "")) == autor.name
            or (hasattr(autor, "roles") and can_manage_events(autor)))


def inicio_do_evento(event):
    """A hora marcada, em Brasília. Data que não dá para ler levanta erro."""
    dt = datetime.fromisoformat(event["scheduled_time"])
    return (dt if dt.tzinfo else dt.replace(tzinfo=BRT)).astimezone(BRT)


def hora_do_evento(event):
    try:
        dt = inicio_do_evento(event)
        return f"{dt:%d/%m/%Y} às {dt:%H:%M} BRT"
    except Exception as e:
        print(f'[hora do evento] {e!r}', file=sys.stderr)
        return str(event["scheduled_time"])


_PING = re.compile(r'(?:(?:@everyone|@here|<@&\d+>)\s*)*')


def primeira_linha(event, ping):
    """O texto da mensagem do evento, acima do painel.

    Menção escrita no título vira texto: o allowed_mentions do envio libera o TIPO de
    ping, e num evento com ping de cargo o <@&outro cargo> do título pingava também
    (SEG-17, revisão de 12/2026)."""
    return f'{ping} {discord.utils.escape_mentions(event["title"])} -- {hora_do_evento(event)}'.strip()


def build_embed(event, assignments, emojis=None):
    slots      = nomes_dos_slots(event)
    assign_map = {a["slot_number"]: a["username"] for a in assignments}
    filled     = len(assign_map)
    total      = len(slots)

    embed = discord.Embed(
        title=cortar("Evento: " + event["title"], LIM_TITULO),
        color=cores.OURO
    )

    if event.get("description"):
        # A descrição é um textarea livre no site — a pessoa cola briefing, lista
        # de build, instruções. Acima de ~4090 chars o Discord recusava o post
        # INTEIRO e o evento nunca aparecia pra guild se inscrever.
        embed.description = cortar("📍 " + event["description"], LIM_DESCRICAO)

    embed.add_field(name="Horário", value=hora_do_evento(event), inline=True)
    embed.add_field(name="Slots", value=str(filled) + "/" + str(total), inline=True)
    embed.add_field(name="\u200b", value="\u200b", inline=True)
    # As instrucoes saem daqui de proposito — ficam so na 1a mensagem do topico
    # (onde a pessoa realmente digita o numero do slot). No embed do ping elas so
    # ocupavam espaco e empurravam a composicao pra baixo.
    link = (event.get("link_url") or "").strip()
    if link:
        # URL crua em vez de "[Abrir](url)": o Discord linka sozinho, e assim dá
        # pra ver PRA ONDE vai antes de clicar (e copiar sem abrir). O cortar é
        # só teto de seguranca — URL nesse tamanho ja nao funcionaria mesmo.
        embed.add_field(name="Link", value=cortar(link, LIM_CAMPO), inline=False)

    if slots:
        id_map = {a["slot_number"]: a["discord_id"] for a in assignments}
        entradas = []
        for i, slot_name in enumerate(slots, 1):
            player     = assign_map.get(i)
            discord_id = id_map.get(i)
            if emojis:
                slot_name = emojis_armas.com_emoji(slot_name, emojis)
            status = "<@" + str(discord_id) + ">" if (player and discord_id) else "`Vazio`"
            entradas.append("**" + str(i) + ".** " + slot_name + "\n" + status)

        # Tr\u00eas colunas ficam bonitas e continuam sendo o padr\u00e3o \u2014 mas cada coluna
        # \u00e9 um campo, e campo estoura em 1024. Com nome de slot longo isso quebra
        # a partir de ~60 slots, e a\u00ed o Discord recusa o post INTEIRO: o evento
        # simplesmente n\u00e3o aparece, e o bot fica repostando a cada 10s pra sempre.
        #
        # Ent\u00e3o: monta em 3 colunas, confere se coube, e s\u00f3 se n\u00e3o couber cai pra
        # lista \u00fanica em v\u00e1rios campos (que aguenta qualquer tamanho). Composi\u00e7\u00e3o
        # de CTA mant\u00e9m o visual; ZvZ de 70 pessoas passa a funcionar.
        colunas = [entradas[i::3] for i in range(3)]
        cabe = all(len("\n\n".join(c)) <= LIM_CAMPO for c in colunas if c)

        if cabe:
            for c in colunas:
                if c:
                    embed.add_field(name="\u200b", value="\n\n".join(c), inline=True)
        else:
            add_lista(embed, "Composi\u00e7\u00e3o", entradas, vazio="_Sem slots._")

    # Imagem da composição (23/12/2026): vem do template, o Discord busca no site.
    if event.get("imagem_url"):
        embed.set_image(url=event["imagem_url"])

    embed.set_footer(text="ID: " + str(event["id"]) + " | XnoMercy Guild")
    return embed


SITE_PADRAO = "https://xnomercy.com"


async def anexar_imagem(event):
    """Põe em event['imagem_url'] o endereço da imagem da composição, se houver.

    Falha aqui nunca impede o evento de sair: sem imagem, o painel fica como era."""
    try:
        iid = await database.run_db(database.get_evento_imagem_id, event["id"])
        if iid:
            site = (await database.run_db(database.get_config, "site_url") or SITE_PADRAO).rstrip("/")
            event["imagem_url"] = site + "/api/comp-imagem/" + str(int(iid))
    except Exception as e:
        print("[imagem do evento] " + str(event.get("id")) + ": " + repr(e), file=sys.stderr)
    return event


HORAS_PARA_ENCERRAR = 12   # evento aberto ha mais que isso depois do horario e' encerrado


class ScheduledEventsCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._paineis_sumidos = set()   # ver _update_embed
        self._tentativas = {}            # evento -> pings que saíram e falhas, ver _contar_falha
        self._estados_devidos = {}       # evento -> (de, para) que o banco fora impediu, ver _trocar_estado
        self._travas_painel = {}         # evento -> asyncio.Lock, ver _update_embed
        self._redesenho_na_fila = set()  # evento com alguem esperando a trava, idem
        self._paineis_conferidos = False # ver _conferir_paineis_depois_do_deploy
        self._datas_ilegiveis = set()    # evento já anotado no log, ver notification_task
        self.post_pending_task.start()
        self.notification_task.start()
        self.reopen_pending_task.start()
        self.delete_pending_task.start()
        self.edit_pending_task.start()

    def _emojis_armas(self):
        """{nome da arma: '<:Nome:id>'} dos emojis de arma que existem no servidor.

        Lido do cache do Discord a cada montagem: emoji novo ou apagado vale no
        próximo update do evento, sem reiniciar o bot. Nunca derruba o ping."""
        try:
            guild = config.get_home_guild(self.bot)
            if not guild:
                return {}
            return {e.name: str(e) for e in guild.emojis if e.name in emojis_armas.ARMAS and e.available}
        except Exception:
            return {}   # sem emoji o ping sai como sempre saiu; não vale poluir o log

    def cog_unload(self):
        self.post_pending_task.cancel()
        self.notification_task.cancel()
        self.reopen_pending_task.cancel()
        self.delete_pending_task.cancel()
        self.edit_pending_task.cancel()

    # ── Conferencia de quem fechou ────────────────────────────────────────────
    @app_commands.command(
        name='conferencia',
        description='Confere quem fechou os slots do evento deste tópico.')
    @app_commands.describe(
        publico='Posta a conferência no tópico pra todos verem (padrão: só você vê)')
    async def conferencia(self, interaction: discord.Interaction, publico: bool = False):
        if not isinstance(interaction.channel, discord.Thread):
            await interaction.response.send_message(
                '❌ Use este comando dentro do tópico do evento.', ephemeral=True)
            return

        await interaction.response.defer(ephemeral=not publico)

        try:
            event = await database.run_db(
                database.get_scheduled_event_by_thread_any_status, str(interaction.channel.id))
        except Exception as db_err:
            print("[conferencia] ERRO DB: " + repr(db_err), file=sys.stderr)
            # Com publico:sim o defer é público: so_para_quem_pediu mantém o erro privado (UX-1).
            await so_para_quem_pediu(interaction, '⚠️ Falha ao consultar o banco. Tente de novo em instantes.')
            return

        if not event:
            await so_para_quem_pediu(interaction, '❌ Este tópico não é de nenhum evento. '
                                                  'Use o comando no tópico criado junto com o evento.')
            return

        try:
            assignments = await database.run_db(database.get_slot_assignments, event['id'])
        except Exception as db_err:
            # Antes o erro virava lista vazia e a conferência dizia "ninguém
            # fechou" com o evento cheio (revisão de 29/10, B-16).
            print("[conferencia] ERRO DB: " + repr(db_err), file=sys.stderr)
            await so_para_quem_pediu(interaction, '⚠️ Falha ao consultar o banco. Tente de novo em instantes.')
            return
        slots       = nomes_dos_slots(event)
        por_slot    = {a['slot_number']: a for a in assignments}

        fechados, vazios = [], []
        for i, nome_slot in enumerate(slots, 1):
            a = por_slot.get(i)
            if a:
                fechados.append('**' + str(i) + '.** ' + nome_slot
                                + ' — <@' + str(a['discord_id']) + '>')
            else:
                vazios.append('**' + str(i) + '.** ' + nome_slot)

        embed = discord.Embed(
            title='📋 Conferência — ' + str(event.get('title', 'Evento')),
            description='**' + str(len(fechados)) + '/' + str(len(slots)) + '** slots fechados',
            color=cores.VERDE if not vazios else cores.OURO,
        )

        # Usa o add_lista compartilhado (discord_utils): a versao local que ficava
        # aqui cuidava do teto de 1024 por campo, mas nao do teto de 6000 do embed
        # inteiro — com 70 slots as duas listas juntas passavam disso. O
        # compartilhado divide o orcamento e corta avisando se nao couber.
        add_lista(embed, '✅ Fecharam (' + str(len(fechados)) + ')', fechados,
                  vazio='_Ninguém fechou ainda._', orcamento=2600)
        add_lista(embed, '⬜ Em aberto (' + str(len(vazios)) + ')', vazios,
                  vazio='_Todos os slots fechados!_', orcamento=5000)

        status = str(event.get('status', ''))
        if status in ('finished', 'cancelled', 'split_done'):
            embed.set_footer(text='Evento encerrado (status: ' + status + ') — inscrições fechadas')

        # Menções dentro de embed não pingam ninguém (o Discord só notifica pelo
        # `content`), então a conferência pública não vira spam de ping.
        await interaction.followup.send(embed=embed, ephemeral=not publico)

    # ── Colocar outra pessoa num slot ─────────────────────────────────────────
    async def _slot_autocomplete(self, interaction: discord.Interaction, current: str):
        """Os slots livres do evento deste tópico, achados pelo número ou pelo nome."""
        try:
            event = await database.run_db(
                database.get_scheduled_event_by_thread, str(interaction.channel_id))
            if not event:
                return []
            ocupados = {a["slot_number"] for a in
                        await database.run_db(database.get_slot_assignments, event["id"])}
        except Exception as e:
            print(f'[adicionar_no_ping] sugestoes: {e!r}', file=sys.stderr)
            return []
        procura, livres = emojis_armas.chave(current), []
        for i, nome in enumerate(nomes_dos_slots(event), 1):
            rotulo = f'{i}. {nome}'
            if i not in ocupados and procura in emojis_armas.chave(rotulo):
                livres.append(app_commands.Choice(name=cortar(rotulo, 100), value=str(i)))
        return livres[:25]      # 25 sugestões de 100 letras: limites do Discord

    @app_commands.command(
        name='adicionar_no_ping',
        description='Coloca uma pessoa num slot do evento deste tópico.')
    @app_commands.describe(
        usuario='Quem vai entrar no evento',
        slot='Escolha um slot livre da lista ou digite o número')
    @app_commands.autocomplete(slot=_slot_autocomplete)
    async def adicionar_no_ping(self, interaction: discord.Interaction, usuario: discord.Member, slot: str):
        if not isinstance(interaction.channel, discord.Thread):
            await interaction.response.send_message(
                '❌ Use este comando dentro do tópico do evento.', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        texto = await self._colocar_no_slot(interaction.channel, interaction.user, usuario, slot)
        await interaction.followup.send(texto, ephemeral=True, allowed_mentions=SEM_MENCOES)

    async def _colocar_no_slot(self, topico, quem, pessoa, slot):
        """Põe `pessoa` no slot, a pedido de `quem`. Devolve o que `quem` vai ler."""
        try:
            event = await database.run_db(database.get_scheduled_event_by_thread, str(topico.id))
            if not event:
                encerrado = await database.run_db(
                    database.get_scheduled_event_by_thread_any_status, str(topico.id))
                return ('🔒 As inscrições deste evento já foram encerradas.' if encerrado else
                        '❌ Este tópico não é de nenhum evento. '
                        'Use o comando no tópico criado junto com o evento.')
        except Exception as e:
            print(f'[adicionar_no_ping] ERRO DB: {e!r}', file=sys.stderr)
            return BANCO_FORA

        if not pode_organizar(event, quem):
            return SO_PUXADOR
        if pessoa.bot:
            return '❌ Bot não entra em evento. Escolha uma pessoa.'
        nomes = nomes_dos_slots(event)
        num   = int(slot) if slot.strip().isdecimal() else 0
        if not 1 <= num <= len(nomes):
            return f'❌ Slot inválido. Escolha um da lista ou digite um número de 1 a {len(nomes)}.'

        result = await database.run_db(
            database.assign_slot, event["id"], num, str(pessoa.id), pessoa.display_name)
        if result == "has_slot":
            try:
                atual = await database.run_db(database.get_player_slot, event["id"], str(pessoa.id))
            except Exception as e:
                print(f'[adicionar_no_ping] get_player_slot: {e!r}', file=sys.stderr)
                atual = None
            if atual is None:
                return (f'❌ **{pessoa.display_name}** já está em outro slot deste evento. '
                        'Veja qual na lista do evento.')
            return (f'❌ **{pessoa.display_name}** já está no slot **{atual}**. Para trocar, digite '
                    f'`-{atual}` aqui no tópico e use o comando de novo.')
        if result == "already_taken":
            return f'❌ O slot **{num}** já está ocupado. Escolha outro da lista.'
        if result == "sem_slot":
            return '❌ ' + VAGAS_MUDARAM.format(num) + ' Escolha outro da lista.'
        if result != "ok":
            return '❌ Não consegui registrar agora (falha no banco). Tente de novo em instantes.'

        print(f'[slots] {pessoa.display_name} ({pessoa.id}) no slot {num} do evento {event["id"]}, '
              f'por {quem.display_name} ({quem.id})')
        await self._update_embed(event["id"])
        try:
            # Mensagem nova no tópico, e não a resposta do comando: é ela que avisa a pessoa.
            await topico.send(
                f'📌 <@{pessoa.id}> agora está no slot **{num}** ({nomes[num - 1]}). '
                f'Quem colocou foi **{quem.display_name}**. Para sair, digite `-{num}`.',
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[pessoa]))
        except Exception as e:
            print(f'[adicionar_no_ping] aviso no topico: {e!r}', file=sys.stderr)
            return (f'✅ **{pessoa.display_name}** entrou no slot **{num}**, mas não consegui avisar '
                    'no tópico. Avise a pessoa.')
        return f'✅ **{pessoa.display_name}** entrou no slot **{num}** ({nomes[num - 1]}).'

    # ── Task: posta eventos pendentes ─────────────────────────────────────────
    @tasks.loop(seconds=10)
    async def post_pending_task(self):
        try:
            for event_id, (de, para) in list(self._estados_devidos.items()):
                await database.run_db(database.reivindicar_evento, event_id, de, para)
                self._estados_devidos.pop(event_id, None)
            pending = await database.run_db(database.get_pending_post_events)
            for event in pending:
                # ╔══════════════════════════════════════════════════════════╗
                # ║  FIX: Atualiza status ANTES de qualquer chamada Discord  ║
                # ║  Evita duplo-post quando o loop roda antes de terminar   ║
                # ╚══════════════════════════════════════════════════════════╝
                # Condicional: só posta quem venceu (ver reivindicar_evento).
                if await database.run_db(database.reivindicar_evento, event["id"], "pending_post", "posting"):
                    await self._post_event(event)
        except Exception as e:
            print("[scheduled_events] Erro post_pending_task: " + str(e), file=sys.stderr)

    @post_pending_task.before_loop
    async def before_post(self):
        await self.bot.wait_until_ready()

    # ── Task: reabre eventos pedidos pelo site ────────────────────────────────
    @tasks.loop(seconds=10)
    async def reopen_pending_task(self):
        try:
            for event in await database.run_db(database.get_pending_reopen_events):
                # Trava o status ANTES de qualquer chamada ao Discord, senão o
                # proximo ciclo pega o mesmo evento e reprocessa em paralelo.
                if await database.run_db(database.reivindicar_evento, event["id"], "pending_reopen", "reopening"):
                    await self._reopen_event(event)
        except Exception as e:
            print("[scheduled_events] Erro reopen_pending_task: " + str(e), file=sys.stderr)

    @reopen_pending_task.before_loop
    async def before_reopen(self):
        await self.bot.wait_until_ready()

    # ── Task: apaga eventos pedidos pelo site ─────────────────────────────────
    @tasks.loop(seconds=10)
    async def delete_pending_task(self):
        try:
            for event in await database.run_db(database.get_pending_delete_events):
                # Trava o status ANTES de falar com o Discord, igual às outras
                # tasks: sem isso o próximo ciclo pega o mesmo evento e tenta
                # apagar o tópico duas vezes.
                if await database.run_db(database.reivindicar_evento, event["id"], "pending_delete", "deleting"):
                    await self._delete_event(event)
        except Exception as e:
            print("[scheduled_events] Erro delete_pending_task: " + str(e), file=sys.stderr)

    @delete_pending_task.before_loop
    async def before_delete(self):
        await self.bot.wait_until_ready()

    # ── Task: leva ao Discord o que foi editado no site ───────────────────────
    @tasks.loop(seconds=10)
    async def edit_pending_task(self):
        try:
            for edicao in await database.run_db(database.get_edicoes_pendentes):
                await self._levar_edicao(edicao)
        except Exception as e:
            print("[scheduled_events] Erro edit_pending_task: " + repr(e), file=sys.stderr)

    @edit_pending_task.before_loop
    async def before_edit(self):
        await self.bot.wait_until_ready()

    async def _levar_edicao(self, edicao):
        """Redesenha a mensagem do evento e conta no tópico o que mudou (C-02)."""
        event_id, chave = edicao["event_id"], ("edicao", edicao["id"])
        try:
            async with self._travas_painel.setdefault(event_id, asyncio.Lock()):
                await self._desenhar_painel(event_id)
            # Marcada ANTES do aviso, como nas outras filas: se o bot cair no meio, o tópico
            # não é pingado de novo a cada 10 s.
            if await database.run_db(database.marcar_edicao, edicao["id"], True):
                await self._avisar_edicao(edicao, self._tentativas.setdefault(chave, {}))
            self._tentativas.pop(chave, None)
        except Exception as e:
            print(f"[edicao] evento {event_id}: {e!r}", file=sys.stderr)
            desiste = self._contar_falha(chave, e)
            await database.run_db(database.marcar_edicao, edicao["id"], desiste)
            if desiste:
                self._tentativas.pop(chave, None)
                event = await database.run_db(database.get_scheduled_event, event_id) or {"title": "?"}
                await log_channel(config.get_home_guild(self.bot),
                                  f'⚠️ O evento **{event["title"]}** mudou no site, mas o Discord não me deixou '
                                  'atualizar a mensagem ou avisar no tópico. Avise quem está inscrito.')

    async def _avisar_edicao(self, edicao, andamento):
        """`andamento["partes"]`: quantas mensagens deste aviso já saíram, para não repetir."""
        event  = await anexar_imagem(await database.run_db(database.get_scheduled_event, edicao["event_id"]))
        topico = (self.bot.get_channel(int(event["thread_id"]))
                  or await self.bot.fetch_channel(int(event["thread_id"])))
        ids    = [i for i in edicao["avisar"].split(",") if i]
        partes = textwrap.wrap(edicao["aviso"], 2000, replace_whitespace=False, break_on_hyphens=False)
        for n in range(andamento.get("partes", 0), len(partes)):
            extra = {}
            if edicao["imagem"] and event.get("imagem_url") and n == len(partes) - 1:
                extra["embed"] = discord.Embed(color=cores.OURO).set_image(url=event["imagem_url"])
            quem = [discord.Object(int(i)) for i in ids if f"<@{i}>" in partes[n]]
            await topico.send(partes[n], **extra,
                              allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=quem))
            andamento["partes"] = n + 1
        # Depois do aviso: tópico parado há um dia está arquivado, e quem o reabre é a mensagem.
        nome = nome_do_topico(event["title"])
        if topico.name != nome:
            with sem_derrubar(f"nome do tópico do evento {event['id']}"):
                await asyncio.wait_for(topico.edit(name=nome), ESPERA_DO_NOME)

    async def _trocar_estado(self, event_id, de, para):
        """Troca o estado do evento SÓ se ele ainda for `de`; True se trocou.

        Quem clicou em Cancelar ou Apagar no site enquanto o bot trabalhava ganha dele
        (V3-05). Com o banco fora, a troca fica anotada e a próxima volta tenta de novo:
        antes o evento ficava preso no meio do caminho até o bot reiniciar."""
        try:
            return await database.run_db(database.reivindicar_evento, event_id, de, para)
        except Exception as e:
            print(f"[scheduled_events] evento {event_id}: {de} -> {para} fica para a próxima volta: {e!r}", file=sys.stderr)
            self._estados_devidos[event_id] = (de, para)
            return False

    def _contar_falha(self, event_id, erro):
        """Mais uma falha deste evento. True quando já não vale insistir."""
        t = self._tentativas.setdefault(event_id, {})
        tipo, limite = ("recusado", TENTATIVAS_RECUSADO) if recusado(erro) else ("fora", TENTATIVAS_FORA)
        t[tipo] = t.get(tipo, 0) + 1
        return t[tipo] >= limite

    async def _apagar_do_discord(self, event):
        """Apaga o tópico e a mensagem do evento. Devolve os erros: lista vazia, nada ficou lá.

        O tópico criado a partir de uma mensagem tem o mesmo id dela. Por isso o message_id
        basta para limpar um post que parou no meio, antes de o banco saber do tópico."""
        mensagem = (event.get("message_id") or "").strip()
        topico   = (event.get("thread_id") or "").strip() or mensagem

        async def canal(cid):
            return self.bot.get_channel(int(cid)) or await self.bot.fetch_channel(int(cid))

        async def achar_mensagem():
            return await (await canal(event["channel_id"])).fetch_message(int(mensagem))

        erros = []
        for nome, id_, achar in (("topico", topico, lambda: canal(topico)), ("mensagem", mensagem, achar_mensagem)):
            if not id_:
                continue
            try:
                await (await achar()).delete()
                print(f"[scheduled_events] evento {event['id']}: {nome} {id_} apagado")
            except discord.NotFound:
                pass          # já não existe — o objetivo era esse mesmo
            except Exception as e:
                print(f"[scheduled_events] evento {event['id']}: {nome} {id_} não foi apagado: {e!r}", file=sys.stderr)
                erros.append(e)
        return erros

    async def _delete_event(self, event):
        """Apaga o tópico e a mensagem de ping, depois o evento no banco.

        Sem isto, apagar o evento no site deixava o tópico vivo no Discord — e a
        galera continuava digitando número de slot num evento que não existia
        mais, sem receber resposta nenhuma.

        A ordem importa: Discord primeiro, banco por último. Com o Discord fora, o
        evento continua no banco e a próxima volta tenta de novo; apagando o banco
        antes, um tópico órfão ficaria sem ninguém pra limpar. Se o Discord recusar,
        o evento sai do banco assim mesmo e o canal de logs conta o que ficou lá.
        """
        event_id = event["id"]
        try:
            # Relê depois de travar: se o post acabou de terminar, os ids só existem agora.
            event = await database.run_db(database.get_scheduled_event, event_id) or event
        except Exception as e:
            print(f"[delete] evento {event_id}: {e!r}", file=sys.stderr)
            await self._trocar_estado(event_id, "deleting", "pending_delete")
            return

        erros = await self._apagar_do_discord(event)
        fora  = [e for e in erros if not recusado(e)]
        if ((fora and not self._contar_falha(event_id, fora[0]))
                or not await database.run_db(database.delete_scheduled_event, event_id)):
            await self._trocar_estado(event_id, "deleting", "pending_delete")
            return
        self._tentativas.pop(event_id, None)
        if erros:
            motivo = ("o bot não tem permissão para apagar" if isinstance(erros[0], discord.Forbidden)
                      else "o Discord não deixou apagar")
            await log_channel(config.get_home_guild(self.bot),
                              f'⚠️ O evento **{event["title"]}** foi apagado no site, mas o tópico ou a mensagem '
                              f'dele ficou no Discord: {motivo}. Apague à mão.')

    async def _reopen_event(self, event):
        """Reabre o evento e relê o tópico atrás de inscrições perdidas.

        Enquanto o evento esteve fechado, quem digitou o número do slot foi
        ignorado (o on_message só registra evento ativo). Aqui o histórico é
        relido do mais antigo pro mais novo e reaplicado com as MESMAS funções
        do fluxo normal — assign_slot devolve 'has_slot' pra quem já está e
        'already_taken' pra slot ocupado, então reprocessar mensagem antiga não
        duplica nem rouba slot de ninguém. Quem foi posto na mão pelo site
        também não é derrubado: o histórico perde pra ocupação atual."""
        event_id  = event["id"]
        thread_id = (event.get("thread_id") or "").strip()

        if not thread_id:
            # Nunca saiu no Discord (canal sem permissão, por exemplo): reabrir é postar.
            print("[reopen] Evento " + str(event_id) + " nunca foi postado — vai para a fila")
            await self._trocar_estado(event_id, "reopening", "pending_post")
            return

        try:
            thread = self.bot.get_channel(int(thread_id))
            if thread is None:
                thread = await self.bot.fetch_channel(int(thread_id))
        except Exception as e:
            # Tópico apagado ou sem acesso — devolve pro estado anterior em vez
            # de deixar o evento preso em "reopening" pra sempre. Queda: tenta de novo.
            print("[reopen] Evento " + str(event_id) + " topico inacessivel: " + repr(e), file=sys.stderr)
            await self._trocar_estado(event_id, "reopening", "finished" if recusado(e) else "pending_reopen")
            return

        relidas = 0

        # Conta pelo ANTES/DEPOIS em vez de somar os assign que deram certo:
        # quem entrou, saiu e voltou no histórico gera dois assign, mas ocupa um
        # slot só — somar daria "2 inscrições recuperadas" pra uma pessoa.
        try:
            event     = await database.run_db(database.get_scheduled_event, event_id) or event
            inscritos = await database.run_db(database.get_slot_assignments, event_id)
            # O número digitado antes de as vagas mudarem de lugar era de outra vaga (C-02).
            desde     = await database.run_db(database.ultima_renumeracao, event_id)
        except Exception as e:
            # Sem conseguir ler quem está inscrito, a releitura não tem base.
            # Volta pra fila: a próxima volta tenta de novo, em vez de o evento
            # ficar preso em 'reopening' até o próximo restart.
            print("[reopen] Evento " + str(event_id) + " sem ler as inscricoes: " + repr(e), file=sys.stderr)
            await self._trocar_estado(event_id, "reopening", "pending_reopen")
            return
        antes, entrou = len(inscritos), quando_entraram(inscritos)
        total = len(parse_slots(event["slots"]))

        try:
            # oldest_first pra reaplicar entrada/saída na ordem em que aconteceram.
            async for msg in thread.history(limit=1000, oldest_first=True, after=desde):
                if msg.author.bot:
                    continue
                texto = msg.content.strip()
                alvo_mencionado = None
                m = _SLOT_COM_ALVO.fullmatch(texto)
                if m:
                    num, alvo_mencionado = int(m.group(1)), m.group(2)
                else:
                    try:
                        num = int(texto)
                    except ValueError:
                        continue

                relidas += 1
                abs_num = abs(num)
                if abs_num < 1 or abs_num > total:
                    continue

                if num > 0:
                    await database.run_db(database.assign_slot, event_id, num,
                                          str(msg.author.id), msg.author.display_name)
                elif abs_num in entrou and msg.created_at < entrou[abs_num]:
                    # Saída mais velha que a entrada de quem está no slot: é de outra
                    # pessoa, ou de antes de ela voltar. Quem entrou pelo
                    # /adicionar_no_ping não tem número no tópico para ser recolocado.
                    continue
                else:
                    await self._reaplicar_saida(event, abs_num, msg.author, alvo_mencionado)
        except Exception as e:
            print("[reopen] Evento " + str(event_id) + " erro na releitura: " + repr(e), file=sys.stderr)

        try:
            depois = len(await database.run_db(database.get_slot_assignments, event_id))
        except Exception as e:
            print("[reopen] Evento " + str(event_id) + " sem recontar: " + repr(e), file=sys.stderr)
            depois = antes
        novos  = max(0, depois - antes)

        if not await self._trocar_estado(event_id, "reopening", "waiting"):
            return      # cancelaram ou apagaram no site durante a releitura
        await self._update_embed(event_id)

        print("[reopen] Evento " + str(event_id) + " reaberto — "
              + str(relidas) + " mensagem(ns) relida(s), "
              + str(antes) + " -> " + str(depois) + " inscricao(oes)")

        try:
            aviso = ("🔓 **Inscrições reabertas!** Pode digitar o número do slot de novo.")
            if novos:
                aviso += ("\n✅ " + str(novos) + " inscrição(ões) que tinham sido perdidas "
                          "foram recuperadas do histórico.")
            await thread.send(aviso, allowed_mentions=SEM_MENCOES)
        except Exception as e:
            print("[reopen] Evento " + str(event_id) + " falha ao avisar no topico: " + repr(e), file=sys.stderr)

    async def _post_event(self, event):
        """Posta o evento no canal e cria o tópico de inscrição. O estado já é "posting".

        O banco sabe da mensagem assim que ela sai, e do tópico antes das instruções. Assim,
        o que falhar até o tópico existir é apagado antes da nova tentativa (mesmo que o bot
        tenha caído no meio), e o que falhar depois não posta o evento de novo. Antes eram
        duas mensagens e dois tópicos, e o ping ficava no tópico morto (V3-04)."""
        event_id = event["id"]
        try:
            # Relê depois de travar: pode ter sido editado no site desde a leitura da fila.
            event = await database.run_db(database.get_scheduled_event, event_id) or event
            if event.get("message_id"):
                await self._apagar_do_discord(event)      # sobra de uma tentativa que parou no meio
            cid     = int(event["channel_id"])
            channel = self.bot.get_channel(cid) or await self.bot.fetch_channel(cid)

            await anexar_imagem(event)
            embed = build_embed(event, [], self._emojis_armas())

            # Monta o ping
            ping_type    = event.get("ping_type", "none")
            ping_role_id = event.get("ping_role_id", "")
            if ping_type == "here":
                ping_str = "@here"
            elif ping_type == "everyone":
                ping_str = "@everyone"
            elif ping_type == "role" and ping_role_id:
                role_ids = [rid.strip() for rid in ping_role_id.split(",") if rid.strip()]
                ping_str = " ".join("<@&" + rid + ">" for rid in role_ids)
            else:
                ping_str = ""

            # Depois de MAX_PINGS_POST tentativas que chegaram a pingar e falharam
            # adiante, as próximas saem sem ping (ver o except lá embaixo).
            pings = self._tentativas.get(event_id, {}).get("pings", 0)
            if pings >= MAX_PINGS_POST:
                ping_str, ping_type = "", "none"

            # Envia a mensagem no canal (único ping). O allowed_mentions libera só
            # o que quem criou o evento escolheu no ping_type — sem ele, um
            # `@everyone` escrito dentro do TÍTULO pingava o servidor inteiro,
            # mesmo com ping_type='none' e sem passar por permissão nenhuma.
            msg = await channel.send(content=primeira_linha(event, ping_str), embed=embed,
                                     allowed_mentions=mencoes_do_ping(ping_type))
            event["message_id"] = str(msg.id)
            if ping_str:
                self._tentativas.setdefault(event_id, {})["pings"] = pings + 1

            if await database.run_db(database.guardar_post_do_evento, event_id, str(msg.id)) != "posting":
                await self._apagar_do_discord(event)      # cancelaram ou apagaram no site agora mesmo
                return
            thread = await msg.create_thread(name=nome_do_topico(event["title"]), auto_archive_duration=1440)
            estado = await database.run_db(database.guardar_post_do_evento, event_id, str(msg.id), str(thread.id))
        except Exception as e:
            print("[scheduled_events] Erro ao postar evento '" + str(event.get("title", "?")) + "': " + repr(e), file=sys.stderr)
            await self._apagar_do_discord(event)
            if not self._contar_falha(event_id, e):
                await self._trocar_estado(event_id, "posting", "pending_post")
                return
            self._tentativas.pop(event_id, None)
            if await self._trocar_estado(event_id, "posting", "finished"):
                await self._avisar_que_nao_saiu(event, e)
            return

        self._tentativas.pop(event_id, None)
        if estado in (None, "deleting"):
            await self._apagar_do_discord(event)          # apagaram no site enquanto o tópico nascia
            return
        print("[scheduled_events] Evento postado: " + event["title"] + " | thread=" + str(thread.id))

        # Instrucoes no tópico. INSTRUCTIONS é constante fixa, então hoje não
        # tem como pingar ninguém — o allowed_mentions vai junto pra regra ser
        # a mesma em todo send de texto, e uma edição futura nesse texto não
        # reabrir a brecha sem querer.
        # A imagem da composição vai junto, na mesma mensagem: é onde a pessoa
        # escolhe o número da vaga.
        extra = {}
        if event.get("imagem_url"):
            extra["embed"] = discord.Embed(color=cores.OURO).set_image(url=event["imagem_url"])
        with sem_derrubar("instruções do evento " + str(event_id)):
            await thread.send(INSTRUCTIONS, allowed_mentions=SEM_MENCOES, **extra)

    async def _avisar_que_nao_saiu(self, event, erro):
        """O bot desistiu de postar: conta para quem criou o evento, por DM, e no canal de logs."""
        motivo, saida = por_que_nao_saiu(erro)
        texto = (f'⚠️ O evento **{event["title"]}** ({hora_do_evento(event)}) não saiu no Discord: {motivo}.\n> {saida}')
        guild = config.get_home_guild(self.bot)
        await log_channel(guild, texto)
        quem = discord.utils.get(guild.members, name=event.get("created_by")) if guild else None
        if quem:
            with sem_derrubar('evento que não saiu: DM', *DM_FECHADA):
                await quem.send(texto, allowed_mentions=SEM_MENCOES)

    async def _reaplicar_saida(self, event, abs_num, autor, alvo_mencionado):
        """Uma saída do histórico, com a mesma regra do _sair_do_slot, sem responder.

        A releitura só tirava quem digitou: o "-13 @Fulano" da staff nem era lido,
        e o "-13" de quem organiza (que tira quem estiver no slot) não tirava
        ninguém. Reabrir devolvia ao slot quem a staff tinha tirado, pelo "13"
        antigo dele (revisão de 29/10, B-20)."""
        event_id = event["id"]
        try:
            organiza = pode_organizar(event, autor)
        except Exception as e:
            print("[reopen] permissao de " + str(autor.id) + ": " + repr(e), file=sys.stderr)
            organiza = False
        if alvo_mencionado and not organiza:
            return    # na hora também foi recusado
        removed = await database.run_db(database.unassign_slot, event_id, abs_num,
                                        alvo_mencionado or str(autor.id))
        if removed is False and not alvo_mencionado and organiza:
            try:
                dono = await database.run_db(database.get_slot_owner, event_id, abs_num)
            except Exception as e:
                print("[reopen] dono do slot " + str(abs_num) + ": " + repr(e), file=sys.stderr)
                return
            if dono:
                await database.run_db(database.unassign_slot, event_id, abs_num, dono)

    async def _confirmar(self, message, emoji, texto):
        """Reação de confirmação; se o Discord recusar, confirma por escrito.

        Quem BLOQUEOU o bot não pode receber reação (o Discord recusa). Antes a
        exceção interrompia o on_message no meio: a pessoa ficava inscrita no
        banco, mas a lista do evento não era atualizada e o slot aparecia
        "Vazio" — sempre com o mesmo player (19/10/2026). E como o
        discord.py não tinha log ligado, o erro nem aparecia.
        """
        try:
            await message.add_reaction(emoji)
        except discord.HTTPException as e:
            print(f"[slots] reacao recusada para {message.author.display_name}: {e!r}")
            try:
                await message.reply(texto, mention_author=False)
            except discord.HTTPException as e2:
                print(f"[slots] nem a resposta foi: {e2!r}")

    async def _entrar_no_slot(self, message, event, abs_num, discord_id, username):
        """Coloca quem digitou no slot. True se o embed precisa ser atualizado.

        Separado do on_message porque ele tinha 185 linhas cuidando de parsing,
        permissao, entrada, saida e remocao de terceiro ao mesmo tempo — e e' o
        caminho mais quente do bot, onde toda mudanca e' arriscada.
        """
        result = await database.run_db(database.assign_slot, event["id"], abs_num, discord_id, username)
        if result == "ok":
            await self._confirmar(message, "✅", f"✅ **{username}** entrou no slot **{abs_num}**.")
        elif result == "has_slot":
            try:
                current = await database.run_db(database.get_player_slot, event["id"], discord_id)
            except Exception as e:
                print(f"[slots] get_player_slot: {e!r}", file=sys.stderr)
                current = None
            if current is None:
                texto = "Você já está em outro slot deste evento. Saia dele primeiro (número negativo)."
            else:
                texto = ("Você já está no slot **" + str(current) + "**. Digite **-"
                         + str(current) + "** para sair primeiro.")
            await self._responder_e_limpar(message, texto, 8)
            return False
        elif result == "sem_slot":
            await self._responder_e_limpar(
                message, VAGAS_MUDARAM.format(abs_num) + " Confira a lista e digite outro número.", 8)
            return False
        elif result == "erro":
            # falha de banco NAO pode virar "ocupado" — o jogador ficaria
            # tentando outro slot achando que o problema e' ele
            await message.reply(
                "Não consegui registrar agora (falha no banco). Tente de novo em instantes.",
                mention_author=False
            )
            return False
        else:
            await self._responder_e_limpar(message, f"Slot **{abs_num}** já está ocupado!")
            return False
        return True

    async def _sair_do_slot(self, message, event, abs_num, discord_id,
                            alvo_mencionado):
        """Tira alguem do slot. True se o embed precisa ser atualizado."""
        organiza = pode_organizar(event, message.author)

        if alvo_mencionado and not organiza:
            await self._responder_e_limpar(
                message, "Só o puxador do evento ou a staff pode tirar outra pessoa do slot.")
            return False

        # SEMPRE tenta tirar quem digitou primeiro. Isso resolve a
        # ambiguidade do "-13" sem perguntar nada: se você está no slot 13,
        # o -13 tira VOCÊ, como sempre foi. Só quando você NÃO está nele é
        # que ele passa a valer pra quem estiver — assim um staff que está
        # no evento nunca tira outra pessoa achando que está saindo.
        alvo_id = alvo_mencionado or discord_id
        removed = await database.run_db(database.unassign_slot, event["id"], abs_num, alvo_id)

        if removed is None:
            # Falha de banco. Antes a excecao subia e a pessoa nao recebia
            # NADA — nem reacao, nem mensagem — e ficava sem saber se saiu.
            await self._responder_e_limpar(
                message, "Não consegui tirar agora (falha no banco). Tente de novo em instantes.")
            return False

        tirou_outro = bool(alvo_mencionado)

        if not removed and not alvo_mencionado and organiza:
            # Não era meu slot, e eu posso tirar: tira quem estiver nele.
            # Sem menção, sem copiar id, sem confirmar nada.
            try:
                dono = await database.run_db(database.get_slot_owner, event["id"], abs_num)
            except Exception as e:
                # Antes o erro virava "ninguém no slot" e a staff lia "Você
                # não está no slot" (revisão de 29/10, B-23).
                print(f"[slots] get_slot_owner: {e!r}", file=sys.stderr)
                await self._responder_e_limpar(
                    message, "Não consegui tirar agora (falha no banco). Tente de novo em instantes.")
                return False
            if dono:
                removed = await database.run_db(
                    database.unassign_slot, event["id"], abs_num, dono)
                if removed is None:
                    await self._responder_e_limpar(
                        message, "Não consegui tirar agora (falha no banco). "
                                 "Tente de novo em instantes.")
                    return False
                alvo_id, tirou_outro = dono, True

        if removed and tirou_outro:
            await self._confirmar(message, "👋", f"👋 Slot **{abs_num}** liberado.")
            # Fica registrado no tópico quem tirou quem — tirar alguém da
            # composição é decisão que a guild precisa conseguir auditar.
            await message.channel.send(
                f"<@{alvo_id}> foi tirado do slot **{abs_num}** por "
                f"**{message.author.display_name}**.",
                allowed_mentions=SEM_MENCOES)
            await self._update_embed(event["id"])
            return False

        if removed:
            await self._confirmar(message, "👋", f"👋 **{message.author.display_name}** saiu do slot **{abs_num}**.")
        else:
            await self._responder_e_limpar(
                message, f"Você não está no slot **{abs_num}**.")
            return False
        return True

    # ── Ouve mensagens nos tópicos ─────────────────────────────────────────────
    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot:
            return
        if not isinstance(message.channel, discord.Thread):
            return

        content = message.content.strip()

        # "-13" tira quem digitou; "-13 @Fulano" tira o Fulano (só puxador do
        # evento ou quem pode gerir eventos). Nasceu de gente que não consegue
        # sair sozinha — pessoa offline, sem acesso ao Discord na hora do CTA —
        # e o slot ficava travado até alguém mexer no banco.
        alvo_mencionado = None
        m = _SLOT_COM_ALVO.fullmatch(content)
        if m:
            num = int(m.group(1))
            alvo_mencionado = m.group(2)
        else:
            try:
                num = int(content)
            except ValueError:
                return

        # Com o autor: em 02/11 um "-12" tirou uma pessoa da vaga e o log nao
        # dizia quem tinha digitado (a mensagem e' apagada depois).
        print("[slots] Thread " + str(message.channel.id) + " num=" + str(num)
              + " por " + message.author.display_name + " (" + str(message.author.id) + ")")

        # run_db: as consultas ao Postgres são síncronas. Chamadas direto aqui, elas
        # travam o bot inteiro enquanto esperam a rede — e ESTE é o caminho mais
        # quente do bot: numa CTA, 20 pessoas digitam o número do slot quase juntas,
        # cada mensagem fazendo várias consultas. Jogando pro executor, o bot segue
        # atendendo todo mundo em paralelo.
        try:
            event = await database.run_db(
                database.get_scheduled_event_by_thread, str(message.channel.id))
        except Exception as db_err:
            # Falha de banco não pode mais sumir em silêncio: a pessoa precisa
            # saber que o número dela NÃO foi registrado, senão ela acha que
            # fechou o slot e ninguém percebe até a hora do evento.
            print("[slots] ERRO DB: " + repr(db_err), file=sys.stderr)
            await self._responder_e_limpar(
                message, "⚠️ Falha ao registrar seu slot agora. **Digite o número de novo.**",
                10, so_a_resposta=True)
            return

        if not event:
            # Antes daqui saía um `return` mudo, e era exatamente esse o problema
            # relatado: gente digitando o número do slot numa thread cujo evento já
            # foi finalizado/cancelado/splitado, sem reação nem resposta — parecia
            # bot quebrado. Só avisa se a thread REALMENTE for de um evento; num
            # tópico qualquer o silêncio continua sendo o certo.
            try:
                encerrado = await database.run_db(
                    database.get_scheduled_event_by_thread_any_status, str(message.channel.id))
            except Exception as db_err:
                print("[slots] ERRO DB (any_status): " + str(db_err), file=sys.stderr)
                return

            if not encerrado:
                return

            print("[slots] Evento " + str(encerrado["id"]) + " ENCERRADO (status="
                  + str(encerrado.get("status")) + ") — inscricao recusada")
            await self._responder_e_limpar(
                message, "🔒 As inscrições de **" + str(encerrado.get("title", "evento"))
                + "** já foram encerradas, seu número não foi registrado.",
                10, so_a_resposta=True)
            return

        print("[slots] Evento OK id=" + str(event["id"]))

        slots   = parse_slots(event["slots"])
        abs_num = abs(num)

        if abs_num < 1 or abs_num > len(slots):
            await self._responder_e_limpar(message, f"Slot inválido. Escolha entre 1 e {len(slots)}.")
            return

        discord_id = str(message.author.id)
        username   = message.author.display_name

        if num > 0:
            if not await self._entrar_no_slot(message, event, abs_num,
                                              discord_id, username):
                return
        else:
            if not await self._sair_do_slot(message, event, abs_num,
                                            discord_id, alvo_mencionado):
                return

        await self._update_embed(event["id"])

    async def _responder_e_limpar(self, message, texto, segundos=6, so_a_resposta=False):
        """Responde no topico e apaga os dois depois (ou so a resposta), pra nao poluir.

        O topico de evento e' so numeros — aviso que fica pra sempre atrapalha
        quem esta lendo a composicao. Falhar ao apagar nao pode derrubar nada:
        a mensagem ja foi entregue, que era o que importava.
        """
        try:
            reply = await message.reply(texto, mention_author=False)
        except Exception as e:
            print(f'[slots] nao consegui responder: {e!r}', file=sys.stderr)
            return
        await asyncio.sleep(segundos)
        for alvo in (reply,) if so_a_resposta else (reply, message):
            with sem_derrubar('slots: apagar mensagem', discord.NotFound):
                await alvo.delete()

    async def _update_embed(self, event_id):
        # Uma atualizacao por vez em cada evento, lendo o banco SO' quando chega a
        # vez. Em 15/10 (evento 801) o "-5" e o "5" da mesma pessoa vieram em
        # segundos: a atualizacao do "-5" leu a vaga vazia, demorou no Discord e
        # editou DEPOIS da do "5" - o painel ficou "Vazio" com ela inscrita.
        #
        # Quem encontra um pedido ja' na fila sai: ele ainda vai ler o banco, entao
        # leva esta mudanca junto. Sem isso, 30 inscricoes em 10 s davam 30 edicoes,
        # o Discord segurava e o painel so' ficava certo 17 s depois da ultima
        # (PERF-02, 12/2026). A marca sai ANTES da leitura: quem chegar depois dela
        # entra na fila de novo.
        if event_id in self._redesenho_na_fila:
            return
        self._redesenho_na_fila.add(event_id)
        trava = self._travas_painel.setdefault(event_id, asyncio.Lock())
        async with trava:
            self._redesenho_na_fila.discard(event_id)
            await self._update_embed_agora(event_id)

    async def _update_embed_agora(self, event_id):
        try:
            await self._desenhar_painel(event_id)
        except Exception as e:
            print(f"[scheduled_events] Erro update embed (evento {event_id}): {e}", file=sys.stderr)

    async def _desenhar_painel(self, event_id):
        """Deixa a mensagem do evento como está no banco. Só com a trava do painel na mão."""
        event       = await database.run_db(database.get_scheduled_event, event_id)
        assignments = await database.run_db(database.get_slot_assignments, event_id)
        if event:
            await anexar_imagem(event)
        embed       = build_embed(event, assignments, self._emojis_armas())

        if not event.get("message_id") or not event.get("channel_id"):
            return

        channel = self.bot.get_channel(int(event["channel_id"]))
        if not channel:
            return

        try:
            msg = await channel.fetch_message(int(event["message_id"]))
        except discord.NotFound:
            # Mensagem do painel apagada à mão no Discord (era como se limpava
            # evento duplicado). O tópico segue vivo e as inscrições valem, mas
            # não há mais painel pra editar. Antes: um "404 Unknown Message"
            # anônimo a cada inscrição, sem dizer de qual evento.
            if event_id not in self._paineis_sumidos:
                self._paineis_sumidos.add(event_id)
                print(f"[scheduled_events] evento {event_id}: a mensagem do painel "
                      "foi apagada no Discord — inscrições continuam valendo, "
                      "mas o painel não atualiza mais")
            return
        # O ping que saiu continua na linha; editar não avisa ninguém de novo.
        linha = primeira_linha(event, _PING.match(msg.content).group().strip())
        extra = {} if linha == msg.content else {
            "content": linha, "allowed_mentions": mencoes_do_ping(event.get("ping_type"))}
        await msg.edit(embed=embed, **extra)

    # ── Notificações via DM ────────────────────────────────────────────────────
    @tasks.loop(minutes=1)
    async def notification_task(self):
        try:
            events = await database.run_db(database.get_active_scheduled_events)
            now    = datetime.now(tz=BRT)

            for event in events:
                # Ignora eventos que ainda estão sendo postados
                if event.get("status") == "posting":
                    continue

                try:
                    dt = inicio_do_evento(event)
                except Exception as e:
                    if event["id"] not in self._datas_ilegiveis:   # uma vez: a volta é de minuto em minuto
                        self._datas_ilegiveis.add(event["id"])
                        print(f'[scheduled_events] evento {event["id"]}: não entendi a data '
                              f'{event.get("scheduled_time")!r}, então não aviso nem encerro sozinho ({e!r})',
                              file=sys.stderr)
                    continue

                diff = (dt - now).total_seconds() / 60

                # Passou 12h do horario e ninguem encerrou: encerra. Em 15/10 havia
                # 8 eventos de 11 a 15/10 presos em "aguardando" - continuavam na
                # lista de ativos do site e o topico aceitava inscricao. O split
                # continua possivel no site depois de encerrado.
                if diff < -HORAS_PARA_ENCERRAR * 60:
                    if await database.run_db(database.encerrar_evento_vencido, event["id"]):
                        print("[scheduled_events] evento " + str(event["id"]) + " ('"
                              + str(event.get("title", "?")) + "') encerrado: "
                              + str(HORAS_PARA_ENCERRAR) + "h depois do horario")
                    continue

                # Janela até o próximo aviso, e não 2 min fixos: com a volta
                # atrasada (deploy, banco lento) o aviso caía fora dos 2 min e não
                # saía. O aviso é marcado ANTES das DMs (reivindicar_aviso), então
                # um restart no meio não manda de novo (revisão de 29/10, B-18).
                if 15 < diff <= 31 and not event["notify_30"]:
                    if await database.run_db(database.reivindicar_aviso, event["id"], 30):
                        await self._notify_dm(event, 30, max(1, round(diff)))
                elif 0 < diff <= 16 and not event["notify_15"]:
                    if await database.run_db(database.reivindicar_aviso, event["id"], 15):
                        await self._notify_dm(event, 15, max(1, round(diff)))
                elif -15 < diff <= 0:       # na hora do CTA, o botão da chamada (chamada.py)
                    chamada = self.bot.get_cog("ChamadaCog")
                    if chamada:
                        await chamada.pedir(event)

        except Exception as e:
            print("[scheduled_events] Erro notification_task: " + str(e), file=sys.stderr)

    @notification_task.before_loop
    async def before_notif(self):
        await self.bot.wait_until_ready()

    async def _notify_dm(self, event, aviso, minutes):
        """aviso: 30 ou 15 (qual marca); minutes: quanto falta de verdade."""
        try:
            assignments = await database.run_db(database.get_slot_assignments, event["id"])
        except Exception as e:
            # Sem a lista não dá pra avisar ninguém: solta a marca pra a próxima
            # volta tentar, em vez de o aviso sumir com "0 DMs".
            print("[scheduled_events] aviso de " + str(aviso) + " min do evento "
                  + str(event["id"]) + " adiado: " + repr(e), file=sys.stderr)
            try:
                await database.run_db(database.update_scheduled_event_notify, event["id"],
                                      **{"notify_" + str(aviso): 0})
            except Exception as e2:
                print("[scheduled_events] nem soltar a marca deu: " + repr(e2), file=sys.stderr)
            return
        try:
            emoji = "⏰" if aviso == 30 else "🚨"
            color = cores.OURO if aviso == 30 else cores.VERMELHO

            thread_link = ""
            if event.get("thread_id") and event.get("channel_id"):
                for guild in self.bot.guilds:
                    thread_link = "https://discord.com/channels/" + str(guild.id) + "/" + event["thread_id"]
                    break

            site_url = await database.run_db(database.get_config, "site_url") or ""

            desc = (
                emoji + " **" + event["title"] + "** começa em **" + str(minutes) + " minutos!**\n\n"
                "Confirme seu slot antes de iniciar! ⚔️"
            )
            if thread_link:
                desc += "\n🔗 [Acessar tópico de inscrição](" + thread_link + ")"
            if site_url:
                desc += "\n🌐 [Site da guild](" + site_url + ")"

            embed = discord.Embed(
                title=emoji + " " + event["title"] + " — em " + str(minutes) + " minutos!",
                description=desc,
                color=color
            )

            dm_count = 0
            for assignment in assignments:
                with sem_derrubar('aviso do evento: DM', *DM_FECHADA):
                    user = await self.bot.fetch_user(int(assignment["discord_id"]))
                    await user.send(embed=embed)
                    dm_count += 1

            print("[scheduled_events] DMs enviados: " + str(dm_count) + " players | evento " + str(event["id"]))

        except Exception as e:
            print("[scheduled_events] Erro notify_dm: " + str(e), file=sys.stderr)

    async def cog_load(self):
        # Destrava eventos que ficaram num estado intermediário porque o bot caiu
        # no meio do trabalho. 'posting' e 'reopening' são marcados ANTES da
        # chamada ao Discord (pra não processar duas vezes) — se o processo morre
        # nesse intervalo, ninguém mais pega o evento: as filas procuram
        # 'pending_post' e 'pending_reopen'.
        #
        # AQUI e não no on_ready: o cog carrega uma vez por processo, antes de
        # conectar, e as filas só começam quando o bot fica pronto (before_loop).
        # O on_ready dispara de novo a cada reconexão e junto com as filas —
        # destravar ali podia devolver pra 'pending_post' um evento que a fila
        # estava postando naquele instante, e ele saía duplicado.
        # Só banco, sem Discord: não precisa esperar a conexão.
        try:
            destravados = await database.run_db(database.requeue_stuck_events)
            if destravados:
                print("[scheduled_events] " + str(destravados)
                      + " evento(s) destravado(s) de posting/reopening")
        except Exception as e:
            # nunca derrubar o carregamento do cog por isso
            print("[scheduled_events] erro ao destravar eventos: " + repr(e), file=sys.stderr)

    @commands.Cog.listener()
    async def on_ready(self):
        try:
            events = await database.run_db(database.get_active_scheduled_events)
            print("[scheduled_events] " + str(len(events)) + " evento(s) ativo(s)")
        except Exception as e:
            print("[scheduled_events] erro ao contar eventos ativos: " + repr(e), file=sys.stderr)
        # Uma vez por processo (o on_ready repete a cada reconexao).
        if not self._paineis_conferidos:
            self._paineis_conferidos = True
            asyncio.create_task(self._conferir_paineis_depois_do_deploy())

    async def _conferir_paineis_depois_do_deploy(self, espera=45):
        """Redesenha os paineis abertos a partir do banco, depois que o bot antigo saiu.

        Num deploy o Railway liga o bot novo antes de desligar o antigo: por uns
        segundos os DOIS respondem no Discord. Em 15/10 (evento 801) o "-5" caiu
        no antigo e o "5" no novo; a edicao atrasada do antigo passou por cima e
        o painel ficou "Vazio" com a pessoa inscrita. A trava do _update_embed
        nao alcanca outro processo; isto corrige qualquer painel que tenha ficado
        velho nessa janela.
        """
        await asyncio.sleep(espera)
        try:
            events = await database.run_db(database.get_active_scheduled_events)
        except Exception as e:
            print("[scheduled_events] conferencia de paineis: " + repr(e), file=sys.stderr)
            return
        n = 0
        for ev in events or []:
            if ev.get("message_id") and ev.get("channel_id"):
                await self._update_embed(ev["id"])
                n += 1
        print("[scheduled_events] " + str(n) + " painel(is) redesenhado(s) depois do deploy")


async def setup(bot):
    await bot.add_cog(ScheduledEventsCog(bot))
