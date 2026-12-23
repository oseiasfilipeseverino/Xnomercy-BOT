
"""
tickets.py — Sistema de tickets com painéis separados por categoria
"""
 
import asyncio
import re
import sys

import cores
import discord
from discord import app_commands
from discord.ext import commands
 
import database
from discord_utils import BANCO_FORA, SEM_MENCOES, log_channel, sem_derrubar
from permissions import SO_LIDERANCA, is_financial
from view_utils import LoggedView


TICKET_TYPES = {
    'recrutamento': {'emoji': '⚔️', 'label': 'Recrutamento',   'color': cores.OURO,   'btn_style': discord.ButtonStyle.primary},
    'suporte':      {'emoji': '🆘', 'label': 'Suporte',         'color': cores.OURO, 'btn_style': discord.ButtonStyle.danger},
    'saque':        {'emoji': '💰', 'label': 'Solicitar Saque', 'color': cores.OURO,   'btn_style': discord.ButtonStyle.success},
    # Regear tem painel próprio e não entra no painel "Todos" (ver regear.py).
    'regear':       {'emoji': '🛡️', 'label': 'Pedir Regear',   'color': cores.OURO,   'btn_style': discord.ButtonStyle.primary},
}
TIPOS_PAINEL_TODOS = ('recrutamento', 'suporte', 'saque')
 
# Salva qual categoria cada tipo de ticket deve usar
# formato: 'ticket_category_recrutamento' -> category_id
def get_ticket_category(guild: discord.Guild, ticket_type: str) -> discord.CategoryChannel | None:
    cat_id = database.get_config(f'ticket_category_{ticket_type}')
    if cat_id:
        return guild.get_channel(int(cat_id))
    return None
 
 
# O Discord recusa a partir de 50 canais numa categoria, e o erro chega como
# "400 Invalid Form Body" — igualzinho a qualquer outro problema de forma, sem
# dizer que é lotação. Em produção isso apareceu como
# "Maximum number of channels in category reached (50)".
MAX_POR_CATEGORIA = 50


async def categoria_com_espaco(guild, categoria, nome_base):
    """A categoria pedida, ou uma continuação dela se estiver lotada.

    Sem isto, arquivar ticket parava de funcionar do dia pra noite — no 51º.
    E parava do pior jeito possível: o `edit()` estourava, caía no except, e o
    except APAGAVA o canal (ver o comentário lá embaixo).

    Devolve None se nem as continuações couberem. Quem chama trata — e nunca
    apagando nada.
    """
    if categoria is None or len(categoria.channels) < MAX_POR_CATEGORIA:
        return categoria
    for n in range(2, 12):
        nome = f'{nome_base} {n}'
        c = discord.utils.get(guild.categories, name=nome)
        if c is None:
            print(f'[tickets] "{categoria.name}" lotada — criando "{nome}"', flush=True)
            try:
                nova = await guild.create_category(nome)
            except Exception as e:
                print(f'[tickets] nao consegui criar "{nome}": {e!r}', flush=True, file=sys.stderr)
                return None
            await log_channel(
                guild, f'📁 A categoria **{categoria.name}** chegou a {MAX_POR_CATEGORIA} canais, o máximo '
                       f'do Discord. Abri **{nome}** para os próximos. Use /arquivar para liberar espaço.')
            return nova
        if len(c.channels) < MAX_POR_CATEGORIA:
            return c
    return None


def nome_do_canal(user) -> str:
    """Apelido do servidor sem a tag de guild: '[NM] Fulano 🏹' -> 'fulano'.

    Antes ia o nome de usuário do Discord ("usuario_99"), que a staff não
    reconhece — o apelido é o nick do Albion. Sem apelido aproveitável, volta
    pro nome de usuário."""
    apelido = re.sub(r'^\s*\[[^\]]*\]\s*', '', getattr(user, 'display_name', '') or '')
    limpo = re.sub(r'[^a-z0-9_-]+', '-', apelido.lower()).strip('-')
    return (limpo or user.name.lower())[:20]


class ReopenTicketView(LoggedView):
    """Substitui o botao Fechar depois que o ticket e' arquivado.

    Antes o Fechar so ficava desabilitado e o canal ficava trancado pra sempre —
    se alguem fechasse por engano, ou o assunto voltasse, so um Lider mexendo nas
    permissoes do canal na mao resolvia."""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label='🔓 Reabrir Ticket', style=discord.ButtonStyle.success,
                       custom_id='xnm:reabrir_ticket')
    async def reabrir(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_financial(interaction.user):
            await interaction.response.send_message(SO_LIDERANCA, ephemeral=True)
            return

        # Mexer em canal e' chamada de rede; defer antes pra nao correr contra os 3s.
        await interaction.response.defer(ephemeral=True)

        if not await database.run_db(database.reopen_ticket_db, str(interaction.channel.id)):
            await interaction.followup.send(
                '❌ Não consegui reabrir. Provavelmente esta pessoa já tem outro '
                'ticket aberto deste tipo — feche o outro primeiro. Se não tiver, '
                'tente de novo em instantes.', ephemeral=True)
            return

        guild = interaction.guild
        try:
            # Devolve a escrita a quem tinha acesso e tira o ✅ do nome.
            overwrites = dict(interaction.channel.overwrites)
            for alvo, ow in overwrites.items():
                if alvo == guild.default_role:
                    continue
                overwrites[alvo] = discord.PermissionOverwrite(
                    read_messages=ow.read_messages, send_messages=True)

            # Volta pra categoria original do tipo (mesmo helper da criação). Se
            # não estiver configurada, fica onde está — melhor que sumir.
            tipo = await database.run_db(database.get_ticket_type_by_channel, str(interaction.channel.id))
            categoria = ((await database.run_db(get_ticket_category, guild, tipo)) if tipo else None) \
                or interaction.channel.category

            # A categoria de tickets ABERTOS também bate os 50 — foi o
            # "Maximum number of channels in category reached" que apareceu no
            # log em 13/08 justamente ao reabrir. Sem espaço, destrava o canal
            # onde ele está: a permissão é o que importa pra pessoa escrever de
            # novo; a categoria é organização.
            com_espaco = await categoria_com_espaco(
                guild, categoria, categoria.name if categoria else 'Tickets')
            await interaction.channel.edit(
                category=com_espaco or interaction.channel.category,
                overwrites=overwrites,
                name=interaction.channel.name.replace('✅│', '', 1),
            )
        except Exception as e:
            print(f'[tickets] erro ao reabrir canal {interaction.channel.id}: {e!r}', file=sys.stderr)
            await interaction.followup.send(
                '⚠️ O ticket voltou pra aberto no banco, mas não consegui destravar '
                'o canal. Avise a liderança.', ephemeral=True)
            return

        try:
            await interaction.message.edit(view=CloseTicketView())
        except Exception as e:
            print(f'[tickets] erro ao restaurar botao Fechar: {e!r}', file=sys.stderr)

        await interaction.channel.send(
            f'🔓 Ticket reaberto por **{interaction.user.display_name}**.',
            allowed_mentions=SEM_MENCOES)
        if tipo == 'regear' or (not tipo and 'regear' in interaction.channel.name.lower()):
            # O pedido cancelado ao fechar volta como estava (BUG-R1).
            import regear
            await regear.ao_reabrir_ticket(interaction.channel, guild, interaction.user.display_name)
        await interaction.followup.send('✅ Ticket reaberto.', ephemeral=True)


async def arquivar_ticket(channel, guild, mensagem_botao=None, quem=None):
    """Fecha o ticket e move pro arquivo, sem nunca apagar. True se moveu.

    Usado pelo botão Fechar e pelo regear, que fecha sozinho ao ser pago.
    `mensagem_botao` é a mensagem do Fechar, que vira Reabrir; sem ela, o
    Reabrir vai numa mensagem nova. `quem` é o nome de quem clicou em Fechar
    (None quando foi o próprio bot), para o canal de logs."""
    try:
        # Tipo real vem do banco (registrado na criação do ticket) — só cai pro
        # nome do canal se por algum motivo não achar o registro (canal antigo,
        # criado antes dessa coluna existir). Antes dependia só do nome, que
        # quebrava se alguém renomeasse o canal manualmente.
        ch_name = (await database.run_db(database.get_ticket_type_by_channel, str(channel.id))
                   or channel.name).lower()
        if 'recrutamento' in ch_name:
            ticket_type = 'recrutamento'
            archive_key = 'category_tickets_recrutamento_finalizado'
            archive_name = '🎯 Tickets Recrutamento Finalizado'
        elif 'suporte' in ch_name:
            ticket_type = 'suporte'
            archive_key = 'category_tickets_suporte_finalizado'
            archive_name = '🆘 Tickets Suporte Finalizado'
        elif 'regear' in ch_name:
            ticket_type = 'regear'
            archive_key = 'category_tickets_regear_finalizado'
            archive_name = '🛡️ Tickets Regear Finalizado'
        else:
            ticket_type = 'saque'
            archive_key = 'category_tickets_saque_finalizado'
            archive_name = '💰 Tickets Saldo Finalizado'
 
        await database.run_db(database.close_ticket_db, str(channel.id))
        if ticket_type == 'regear':
            # Fechado antes de pagar: o pedido sai da lista de compras.
            import regear
            await regear.ao_fechar_ticket(channel, guild, quem)

        # Busca ou cria categoria de arquivo
        cat_id = await database.run_db(database.get_config, archive_key)
        category = guild.get_channel(int(cat_id)) if cat_id else None
 
        if not category:
            category = discord.utils.get(guild.categories, name=archive_name)
        if not category:
            category = await guild.create_category(archive_name)
            await database.run_db(database.set_config, archive_key, str(category.id))
            # Dois tickets fechados quase juntos passavam os dois pelas
            # checagens acima e criavam duas categorias com o mesmo nome.
            # Reconsulta depois de gravar: quem perdeu a corrida adota a
            # categoria do outro e apaga a sua, que está vazia.
            vencedora = await database.run_db(database.get_config, archive_key)
            if vencedora and vencedora != str(category.id):
                perdedora, category = category, guild.get_channel(int(vencedora)) or category
                with sem_derrubar('tickets: apagar a categoria duplicada', discord.NotFound):
                    await perdedora.delete(reason='Categoria de arquivo duplicada')
 
        # Troca o Fechar pelo Reabrir. Antes o botao so ficava desabilitado e
        # o canal ficava trancado pra sempre — fechar por engano exigia um
        # Lider ajustando permissao na mao.
        if mensagem_botao is not None:
            await mensagem_botao.edit(view=ReopenTicketView())
        else:
            # Fechado pelo bot (regear pago): o botão Reabrir vai numa
            # mensagem nova, pra staff ainda poder voltar atrás.
            await channel.send('🔒 Ticket arquivado.', view=ReopenTicketView())
 
        # Move para arquivo
        overwrites = dict(channel.overwrites)
        overwrites[guild.default_role] = discord.PermissionOverwrite(read_messages=False)
        # Apenas quem já tinha acesso mantém, mas sem poder escrever
        for target, ow in overwrites.items():
            if target != guild.me:
                overwrites[target] = discord.PermissionOverwrite(
                    read_messages=ow.read_messages,
                    send_messages=False
                )
 
        # Se a categoria de arquivo estiver nos 50, usa a continuação.
        # O `or category` no fim importa: sem espaço em nenhuma das 11
        # continuações a função devolve None, e `edit(category=None)` tira o
        # canal de QUALQUER categoria — o ticket arquivado reaparece solto no
        # topo da lista de canais, que é o oposto de arquivar. O caminho de
        # reabrir já tratava isso; este ficou de fora.
        category = await categoria_com_espaco(guild, category, archive_name) or category

        # Só prefixa o ✅ uma vez: arquivar → reabrir → arquivar empilhava
        # "✅│✅│…" e o nome de canal tem teto de 100 caracteres no Discord.
        nome_atual = channel.name
        novo_nome = nome_atual if nome_atual.startswith('✅') else f'✅│{nome_atual}'

        await channel.edit(
            category=category,
            overwrites=overwrites,
            name=novo_nome[:100]
        )
        return True
    except Exception as e:
        # NUNCA apagar. Antes este except fazia `channel.delete()`,
        # e foi o que aconteceu 6 vezes em 13-14/08: a categoria de arquivo
        # bateu os 50 canais do Discord, o edit() estourou com 400, e o
        # histórico do ticket foi DESTRUÍDO. A pessoa via "Movendo para o
        # arquivo..." e o canal sumia; o único rastro era esta linha de log.
        #
        # Canal aberto no lugar errado é um incômodo. Canal apagado é perda
        # de dado que ninguém pede de volta porque ninguém sabe que existiu.
        print(f'[tickets] falha ao arquivar canal {channel.id}: {e!r}',
              flush=True, file=sys.stderr)
        with sem_derrubar('tickets: aviso de que não arquivou'):
            await channel.send(
                '⚠️ O ticket foi marcado como **fechado**, mas não consegui movê-lo '
                'para o arquivo — o canal continua aqui, com o histórico intacto.\n'
                'Avise a liderança: pode ser que as categorias de arquivo estejam '
                'lotadas (o Discord permite 50 canais por categoria).')


class CloseTicketView(LoggedView):
    def __init__(self):
        super().__init__(timeout=None)
 
    @discord.ui.button(label='🔒 Fechar Ticket', style=discord.ButtonStyle.danger, custom_id='xnm:fechar_ticket')
    async def fechar(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Regear já na mão da staff (enviado, aprovado, pagando): só a staff
        # fecha. Antes o player fechava e cancelava o próprio regear aprovado
        # sem saber (BUG-R1, revisão de dezembro). A conferência vem ANTES do
        # defer: depois de um defer público, a recusa "só para você" sairia
        # para o canal inteiro (é assim que o Discord trata o 1º followup).
        if 'regear' in (interaction.channel.name or '').lower():
            import regear
            try:
                status = await asyncio.wait_for(
                    database.run_db(regear.status_do_canal, interaction.channel.id), timeout=2.5)
            except Exception as e:
                print(f'[tickets] status do regear em {interaction.channel.id}: {e!r}', file=sys.stderr)
                await interaction.response.send_message(
                    '⚠️ Não consegui conferir o pedido de regear agora, então o ticket continua aberto. '
                    'Tente de novo em instantes.', ephemeral=True)
                return
            if status in regear.SO_STAFF_FECHA and not (regear.e_staff(interaction.user)
                                                         or is_financial(interaction.user)):
                await interaction.response.send_message(
                    f'🔒 Seu pedido de regear está **{status}**, já com a staff. O ticket fecha sozinho '
                    'quando o regear for pago. Se quiser desistir do pedido, chame a staff aqui no ticket.',
                    ephemeral=True)
                return

        # defer PUBLICO: a confirmacao abaixo e' publica de proposito (quem esta
        # no canal ve que o ticket foi encerrado). Fechar mexe em categoria,
        # permissoes e nome do canal — passa fácil dos 3s do Discord.
        await interaction.response.defer()
        await interaction.followup.send('🔒 Ticket encerrado! Movendo para o arquivo...')
        await arquivar_ticket(interaction.channel, interaction.guild, interaction.message,
                              quem=interaction.user.display_name)
 
 
async def enviar_segunda_mensagem(ch, chave: str, cor):
    """Mensagem a mais depois do painel do ticket (26/11: recrutamento).
    O texto fica em ticket_messages com a chave `chave` e é editado pelo
    /configurar_ticket. Mensagem vazia ou "-" desliga. Se falhar, só registra:
    o painel com as perguntas já foi e o ticket segue normal."""
    try:
        msg = await database.run_db(database.get_ticket_message, chave)
        texto = (msg or {}).get('message') or ''
        if texto.strip() in ('', '-'):
            return
        titulo = (msg.get('title') or '').strip()
        embed = discord.Embed(title=titulo if titulo not in ('', '-') else None,
                              description=texto, color=cor)
        await ch.send(embed=embed)
    except Exception as e:
        print(f'[tickets] 2ª mensagem ({chave}) não enviada em {getattr(ch, "id", "?")}: {e!r}', file=sys.stderr)


class TicketButton(discord.ui.Button):
    def __init__(self, ticket_type: str):
        cfg = TICKET_TYPES[ticket_type]
        super().__init__(
            label=cfg['label'],
            emoji=cfg['emoji'],
            style=cfg['btn_style'],
            custom_id=f'xnm:ticket_{ticket_type}'
        )
        self.ticket_type = ticket_type
 
    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        user  = interaction.user
 
        # Defer imediato: criar o canal no Discord leva 200-500ms e o botão ficava
        # mudo esse tempo todo. Quem clicava achava que não funcionou e clicava de
        # novo — e os dois cliques criavam um canal cada.
        await interaction.response.defer(ephemeral=True)

        # Reserva a vaga no banco ANTES de criar o canal. O índice parcial único
        # (um aberto por pessoa+tipo) faz o segundo clique perder aqui, em vez de
        # perder depois — quando já teria criado um canal órfão.
        try:
            ticket_id = await database.run_db(database.reservar_ticket, str(user.id), user.display_name, self.ticket_type)
        except Exception as e:
            print(f'[tickets] erro ao reservar ticket de {user.id}: {e!r}', file=sys.stderr)
            await interaction.followup.send(
                '⚠️ Não consegui abrir o ticket agora. Tente de novo em instantes.', ephemeral=True)
            return

        if ticket_id == 'erro':
            # Falha de banco. NÃO pode cair no ramo de baixo: a pessoa leria
            # "você já tem um ticket aberto" sem ter nenhum, e não teria como abrir.
            await interaction.followup.send(
                '⚠️ Não consegui abrir o ticket agora (falha no banco). '
                'Tente de novo em instantes.', ephemeral=True)
            return

        if ticket_id is None:
            # Perdeu a reserva: ou já tinha um aberto, ou foi o 2º clique.
            try:
                existing = await database.run_db(database.get_open_ticket, str(user.id), self.ticket_type)
            except Exception as e:
                print(f'[ticket aberto] {e!r}', file=sys.stderr)
                existing = None
            sem_canal = not existing or existing['channel_id'].startswith(database.RESERVA_PREFIXO)
            ch = None if sem_canal else guild.get_channel(int(existing['channel_id']))
            if sem_canal:
                texto = ('⚠️ Você já tem um ticket deste tipo aberto ou sendo criado. Procure o canal dele na '
                         'lista; se não aparecer em um minuto, avise quem cuida do bot.')
            elif ch is None:
                # O canal foi apagado à mão, mas o ticket segue aberto no banco.
                texto = ('❌ Você já tem um ticket deste tipo, mas o canal dele não existe mais. '
                         'Avise quem cuida do bot para liberar.')
            elif self.ticket_type == 'regear':
                # Regear aceita vários tickets abertos; só barra o que ainda não
                # foi enviado (a morte nova entra nele, que aceita várias builds).
                texto = (f'❌ Você já tem um pedido de regear sendo montado: {ch.mention}\n'
                         'Adicione a morte nova nele, ou envie esse pedido e depois abra outro.')
            else:
                texto = (f'❌ Você já tem um ticket aberto: {ch.mention}\n'
                         'Fale por ele, ou clique em **Fechar Ticket** lá e abra outro.')
            await interaction.followup.send(texto, ephemeral=True)
            return

        # Daqui até confirmar_ticket, QUALQUER falha solta a reserva. Antes só a
        # criação do canal soltava: um erro em get_permission_roles (None em
        # falha de banco -> TypeError no for) ou na categoria deixava a reserva
        # presa, e a pessoa via "você já tem um ticket aberto: já existe" pra
        # sempre, sem canal nenhum (revisão de 29/10, B-05).
        ch = None
        try:
            # Categoria do ticket (mesma onde o painel foi postado)
            category = await database.run_db(get_ticket_category, guild, self.ticket_type)
            if not category:
                # Fallback: mesma categoria do canal atual
                category = interaction.channel.category
            # A categoria aceita no máximo 50 canais. Em 14/12 ela lotou numa
            # semana de muito regear e ninguém conseguia abrir ticket daquele
            # tipo (BUG-T1). Lotada, o ticket nasce na continuação ("... 2").
            if category is not None:
                com_espaco = await categoria_com_espaco(guild, category, category.name)
                if com_espaco is None:
                    raise RuntimeError(f'categoria "{category.name}" e as continuações estão lotadas')
                category = com_espaco

            # Permissões do canal
            overwrites = {
                guild.default_role: discord.PermissionOverwrite(read_messages=False),
                user:               discord.PermissionOverwrite(read_messages=True, send_messages=True),
                guild.me:           discord.PermissionOverwrite(read_messages=True, send_messages=True, manage_channels=True),
            }

            # Adiciona cargos com permissão de ver este tipo de ticket. None =
            # banco falhou: sem a lista a staff não veria o ticket, então para.
            perm_map = {
                'recrutamento': 'recruit_tickets',
                'suporte':      'support_tickets',
                'saque':        'saque_tickets',
                'regear':       'regear',
            }
            cargos = await database.run_db(database.get_permission_roles, perm_map[self.ticket_type])
            if cargos is None:
                raise RuntimeError('cargos do ticket indisponíveis (banco)')
            for role_name in cargos:
                role = discord.utils.get(guild.roles, name=role_name)
                if role:
                    overwrites[role] = discord.PermissionOverwrite(read_messages=True, send_messages=True)

            ch = await guild.create_text_channel(
                name=f'🎫│{self.ticket_type}-{nome_do_canal(user)}',
                overwrites=overwrites,
                category=category,
                topic=f'Ticket de {self.ticket_type} | {user.display_name}'
            )
            if await database.run_db(database.confirmar_ticket, ticket_id, ch.id) is False:
                raise RuntimeError('confirmar_ticket não gravou o canal')
        except Exception as e:
            print(f'[tickets] falha ao abrir ticket de {user.id}: {e!r}', file=sys.stderr)
            if ch is not None:
                try:
                    await ch.delete(reason='ticket não registrado')
                except Exception as e2:
                    print(f'[tickets] canal órfão {ch.id} não apagado: {e2!r}', file=sys.stderr)
            try:
                await database.run_db(database.cancelar_reserva_ticket, ticket_id)
            except Exception as e3:
                print(f'[tickets] reserva {ticket_id} não cancelada: {e3!r}', file=sys.stderr)
            await interaction.followup.send(
                '⚠️ Não consegui abrir o ticket agora. Tente de novo em instantes; '
                'se continuar, avise a liderança.', ephemeral=True)
            return

        # Mensagem editavel do ticket - get_ticket_message() volta None se ninguem
        # configurou esse tipo ainda (/configurar_ticket) OU se o banco teve um
        # soluco momentaneo na hora da consulta. Sem fallback aqui, o canal ja
        # criado acima ficava PARA SEMPRE vazio: a excecao de acessar ticket_msg['title']
        # interrompia o codigo antes do ch.send() (mensagem de boas-vindas) E antes
        # do interaction.response (confirmacao pro usuario) - ninguem, nem staff nem
        # quem abriu, ficava sabendo que o ticket "nasceu quebrado".
        ticket_msg = await database.run_db(database.get_ticket_message, self.ticket_type)
        cfg        = TICKET_TYPES[self.ticket_type]

        title   = ticket_msg['title']   if ticket_msg else f"{cfg['emoji']} {cfg['label']} | XnoMercy"
        message = ticket_msg['message'] if ticket_msg else (
            'Ticket aberto! A liderança vai atender em breve.\n\n'
            '_(Mensagem padrão deste ticket não configurada — avise a liderança '
            'para ajustar em /configurar_ticket.)_'
        )
        embed = discord.Embed(title=title, description=message, color=cfg['color'])
        embed.set_author(name=user.display_name, icon_url=user.display_avatar.url)
        embed.set_footer(text=f'XnoMercy Guild | Clique em Fechar quando resolver')

        try:
            await ch.send(content=user.mention, embed=embed, view=CloseTicketView())
            if self.ticket_type == 'recrutamento':
                await enviar_segunda_mensagem(ch, 'recrutamento_2', cfg['color'])
            if self.ticket_type == 'regear':
                import regear
                await regear.iniciar_pedido(ch, user)
            # Some sozinha: sem isso a confirmação ficava empilhada no canal do
            # painel (e virava "#desconhecido" depois que o ticket era apagado).
            aviso = await interaction.followup.send(f'✅ Ticket criado! {ch.mention}',
                                                    ephemeral=True, wait=True)
            with sem_derrubar('tickets: apagar a confirmação', discord.NotFound):
                await aviso.delete(delay=10)
        except Exception as e:
            # Canal ja existe e esta registrado no banco -- mesmo se o envio da
            # mensagem falhar (rate limit, permissao), avisa quem abriu em vez de
            # deixar a interacao simplesmente "falhar" sem explicacao nenhuma.
            print(f'[tickets] Erro ao enviar mensagem inicial do ticket {ch.id}: {e}', file=sys.stderr)
            with sem_derrubar('tickets: resposta'):
                await interaction.followup.send(
                    f'⚠️ Ticket criado em {ch.mention}, mas houve um erro ao postar a mensagem inicial. '
                    f'Avise a liderança.', ephemeral=True)
 
 
# ── Painéis individuais por tipo ───────────────────────────────────────────────
 
class RecrutamentoPanel(LoggedView):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketButton('recrutamento'))
 
class SuportePanel(LoggedView):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketButton('suporte'))
 
class SaquePanel(LoggedView):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketButton('saque'))

class RegearPanel(LoggedView):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketButton('regear'))

# Painel completo com os 3 botões (opcional)
class TicketPanel(LoggedView):
    def __init__(self):
        super().__init__(timeout=None)
        for t in TIPOS_PAINEL_TODOS:
            self.add_item(TicketButton(t))
 
 
PAINEIS_KEY = 'paineis_postados'   # "canal:mensagem canal:mensagem ..."


class TicketsCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        bot.add_view(RecrutamentoPanel())
        bot.add_view(SuportePanel())
        bot.add_view(SaquePanel())
        bot.add_view(RegearPanel())
        bot.add_view(TicketPanel())
        bot.add_view(CloseTicketView())
        # Sem registrar aqui, o botao Reabrir das mensagens antigas fica mudo
        # depois de um restart do bot — clicar nao faz nada, sem erro nem aviso.
        bot.add_view(ReopenTicketView())

    @app_commands.command(
        name='arquivar',
        description='[LÍDER] Apaga os canais dos tickets já fechados.')
    @app_commands.describe(
        confirmar='Digite APAGAR para confirmar — a ação não tem volta.')
    async def arquivar(self, interaction: discord.Interaction, confirmar: str = ''):
        if not is_financial(interaction.user):
            await interaction.response.send_message(SO_LIDERANCA, ephemeral=True)
            return

        fechados = await database.run_db(database.get_closed_tickets)
        if not fechados:
            await interaction.response.send_message(
                BANCO_FORA if fechados is None else 'ℹ️ Nenhum ticket fechado pra arquivar.', ephemeral=True)
            return

        # Confirmacao por digitacao: apagar canal e' irreversivel e leva junto todo
        # o historico da conversa. Um clique errado nao pode bastar.
        if confirmar.strip().upper() != 'APAGAR':
            exemplos = ', '.join(f'{t["username"]} ({t["ticket_type"]})'
                                 for t in fechados[:5])
            await interaction.response.send_message(
                f'⚠️ Isso vai **apagar {len(fechados)} canal(is)** de ticket fechado, '
                f'com todo o histórico — não tem volta.\n'
                f'Exemplos: {exemplos}{"…" if len(fechados) > 5 else ""}\n\n'
                f'Pra confirmar, rode `/arquivar confirmar:APAGAR`.',
                ephemeral=True)
            return

        # Apagar N canais e' N chamadas ao Discord (~300ms cada): defer antes.
        await interaction.response.defer(ephemeral=True)

        apagados, nao_achados, erros = [], 0, 0
        for t in fechados:
            ch = interaction.guild.get_channel(int(t['channel_id'])) \
                if t['channel_id'].isdigit() else None
            if ch is None:
                # Canal ja nao existe (apagado na mao) — o registro sai junto,
                # senao ficaria pra sempre na lista de fechados.
                nao_achados += 1
                apagados.append(t['channel_id'])
                continue
            try:
                await ch.delete(reason=f'/arquivar por {interaction.user.display_name}')
                apagados.append(t['channel_id'])
            except Exception as e:
                erros += 1
                print(f'[tickets] erro ao apagar canal {t["channel_id"]}: {e!r}', file=sys.stderr)

        # So remove do banco o que realmente saiu — o que falhou continua na
        # lista pra tentar de novo.
        removidos = await database.run_db(database.delete_tickets, apagados)

        resumo = f'🗑️ **{removidos}** ticket(s) arquivado(s).'
        if nao_achados:
            resumo += f'\n• {nao_achados} canal(is) já não existia(m) — registro limpo.'
        if erros:
            resumo += (f'\n• ⚠️ {erros} não saíram e continuam na lista. Confira se o bot tem a permissão '
                       '**Gerenciar Canais** e rode de novo.')

        # O log vem PRIMEIRO e vai pra outro canal: rodando o /arquivar de
        # dentro de um ticket fechado, o canal da interação é apagado no meio e
        # o followup abaixo estoura 404 — o trabalho foi feito, mas o comando
        # terminava em erro e sem registro nenhum de quanto tinha arquivado.
        await log_channel(
            interaction.guild,
            f'🗑️ **{interaction.user.display_name}** arquivou {removidos} ticket(s) fechado(s).')

        try:
            await interaction.followup.send(resumo, ephemeral=True)
        except discord.NotFound:
            # Canal onde o comando foi usado deixou de existir. Nada a fazer —
            # o registro já está no canal de logs.
            print('[tickets] /arquivar: canal da interacao foi apagado, '
                  'resumo so no log — ' + resumo.replace('\n', ' '))
 
    @app_commands.command(
        name='postar_painel',
        description='[LÍDER] Posta o painel de ticket no canal atual.'
    )
    @app_commands.describe(tipo='Tipo do painel a postar')
    @app_commands.choices(tipo=[
        app_commands.Choice(name='⚔️ Recrutamento',   value='recrutamento'),
        app_commands.Choice(name='🆘 Suporte',         value='suporte'),
        app_commands.Choice(name='💰 Solicitar Saque', value='saque'),
        app_commands.Choice(name='🛡️ Regear',          value='regear'),
        app_commands.Choice(name='🎫 Todos (3 botões)', value='todos'),
    ])
    async def postar_painel(self, interaction: discord.Interaction, tipo: str):
        if not is_financial(interaction.user):
            await interaction.response.send_message(SO_LIDERANCA, ephemeral=True)
            return
 
        # defer PUBLICO: o painel abaixo e' a mensagem que a guild vai clicar
        # por meses, entao tem que ser publica. Como followup ela continua sendo
        # mensagem de verdade, com os botoes persistentes.
        await interaction.response.defer()

        # Salva a categoria do canal atual como categoria deste tipo de ticket
        if tipo != 'todos' and interaction.channel.category:
            await database.run_db(database.set_config, 
                f'ticket_category_{tipo}',
                str(interaction.channel.category_id)
            )
 
        cfg_map = {
            'recrutamento': ('⚔️ Recrutamento | XnoMercy',
                             'Clique abaixo para iniciar o processo de recrutamento na guild!',
                             RecrutamentoPanel()),
            'suporte':      ('🆘 Suporte | XnoMercy',
                             'Clique abaixo para abrir um ticket de suporte ou denúncia.',
                             SuportePanel()),
            'saque':        ('💰 Solicitar Saque | XnoMercy',
                             'Clique abaixo para solicitar o saque do seu saldo acumulado.',
                             SaquePanel()),
            'regear':       ('🛡️ Regear | XnoMercy',
                             'Morreu com a build da guild ou trashou peças?\n'
                             'Clique abaixo, monte o pedido e envie para a staff.\n\n'
                             'Entram só **arma, off-hand, elmo, peito e bota**.',
                             RegearPanel()),
            'todos':       ('🎫 Central de Atendimento | XnoMercy',
                             '⚔️ **Recrutamento** — Quer entrar na guild?\n'
                             '🆘 **Suporte** — Dúvidas ou problemas?\n'
                             '💰 **Solicitar Saque** — Sacar sua prata acumulada',
                             TicketPanel()),
        }
 
        title, desc, view = cfg_map[tipo]
        embed = discord.Embed(title=title, description=desc, color=cores.OURO)
        if interaction.guild.icon:
            embed.set_thumbnail(url=interaction.guild.icon.url)
        embed.set_footer(text='XnoMercy Guild')

        msg = await interaction.followup.send(embed=embed, view=view, wait=True)
        # Guarda onde o painel ficou: o link do icone na miniatura morre quando o
        # icone do servidor muda (02/11: painel de junho "Falha ao carregar a
        # imagem"). on_guild_update usa esta lista para trocar a miniatura.
        try:
            atuais = (await database.run_db(database.get_config, PAINEIS_KEY)).split()
            atuais.append(f'{msg.channel.id}:{msg.id}')
            await database.run_db(database.set_config, PAINEIS_KEY, ' '.join(atuais[-50:]))
        except Exception as e:
            print(f'[tickets] painel postado, mas nao guardei o id: {e!r}', file=sys.stderr)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        """Canal de ticket apagado à mão: solta o ticket. Ele ficava aberto no banco, e a pessoa nunca
        mais conseguia abrir outro do mesmo tipo."""
        try:
            await database.run_db(database.close_ticket_db, str(channel.id))
        except Exception as e:
            print(f'[tickets] canal {channel.id} apagado, e o ticket dele não foi solto: {e!r}', file=sys.stderr)

    @commands.Cog.listener()
    async def on_guild_update(self, antes, depois):
        if antes.icon == depois.icon:
            return
        paineis = (await database.run_db(database.get_config, PAINEIS_KEY)).split()
        vivos = []
        for item in paineis:
            canal_id, msg_id = (int(x) for x in item.split(':'))
            canal = depois.get_channel(canal_id)
            if canal is None:
                continue
            try:
                msg = await canal.fetch_message(msg_id)
                embed = msg.embeds[0]
                if depois.icon:
                    embed.set_thumbnail(url=depois.icon.url)
                else:
                    embed.set_thumbnail(url=None)
                await msg.edit(embed=embed)
                vivos.append(item)
            except discord.NotFound:
                pass                      # painel apagado: sai da lista
            except Exception as e:
                vivos.append(item)        # erro passageiro: tenta na proxima troca
                print(f'[tickets] miniatura do painel {item}: {e!r}', file=sys.stderr)
        print(f'[tickets] icone mudou: {len(vivos)} de {len(paineis)} paineis atualizados ou mantidos')
        if vivos != paineis:
            await database.run_db(database.set_config, PAINEIS_KEY, ' '.join(vivos))

    @app_commands.command(name='configurar_ticket', description='[LÍDER] Edita a mensagem de um tipo de ticket.')
    @app_commands.describe(
        tipo='Tipo do ticket',
        titulo='Novo título ("-" para sem título)',
        mensagem='Nova mensagem (use \\n para quebrar linha; na 2ª mensagem, "-" desliga)'
    )
    @app_commands.choices(tipo=[
        app_commands.Choice(name='Recrutamento', value='recrutamento'),
        app_commands.Choice(name='Recrutamento (2ª mensagem)', value='recrutamento_2'),
        app_commands.Choice(name='Suporte',      value='suporte'),
        app_commands.Choice(name='Saque',        value='saque'),
        app_commands.Choice(name='Regear',       value='regear'),
    ])
    async def configurar_ticket(self, interaction: discord.Interaction, tipo: str, titulo: str, mensagem: str):
        # defer antes de tudo: as consultas abaixo passam pelo run_db (nao
        # travam o bot), mas ainda demoram — e o Discord desiste da interacao
        # em 3s. Sem isto a pessoa fica no "..." e a resposta nunca chega.
        # Deferido, todo envio daqui pra frente e' followup.
        await interaction.response.defer(ephemeral=True)
        if not is_financial(interaction.user):
            await interaction.followup.send(SO_LIDERANCA, ephemeral=True)
            return
        await database.run_db(database.set_ticket_message, tipo, titulo, mensagem.replace('\\n', '\n'))
        await interaction.followup.send(f'✅ Mensagem do ticket **{tipo}** atualizada!', ephemeral=True)
 
 
async def setup(bot):
    await bot.add_cog(TicketsCog(bot))
