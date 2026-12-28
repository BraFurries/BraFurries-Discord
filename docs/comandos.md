# Comandos do Coddy

> Todos os comandos usam **slash commands** (ex.: `/xp`).
> Catálogo revisado para cobrir comandos e grupos atualmente presentes no projeto.

## Catálogo completo de comandos

### Ajuda
- `/ajuda` — mostra um guia geral com os principais comandos para membros.
- `/ajuda-staff` **(staff)** — exibe os comandos operacionais usados pela equipe de staff.
- `/ajuda-admin` **(staff/admin)** — mostra comandos avançados de administração e configuração global.

### Registro e informações
- `/registrar local` — registra sua localidade para recursos da comunidade.
- `/registrar aniversario` — registra/atualiza sua data de aniversário.
- `/furros_na_area` — lista membros registrados por região/localidade.
- `/aniversarios` — consulta próximos aniversariantes.
- `/perfil` — mostra informações de perfil e progresso do membro.
- `/registrar_usuario` **(staff)** — registra manualmente um usuário quando o autoatendimento não for possível.

### Eventos
- `/eventos` — lista eventos disponíveis e próximos eventos.
- `/evento` — consulta detalhes de um evento específico.
- O gerenciamento administrativo de eventos não é mais realizado pelo Coddy.

### XP e roleplay
- `/xp` — mostra seu XP atual e progresso.
- `/xp_ranking` — exibe ranking de XP do servidor.
- `/daily` — resgata recompensa diária.
- `/admin-xp ajustar` **(staff)** — ajusta XP de membros manualmente.
- `/admin-xp config` **(staff)** — configura regras/sistema de XP.
- A simulação da curva de progressão XP é feita no painel Web do Coddy.
- `/rp banho` — ação de roleplay temática.
- `/rp trabalhar` — ação de roleplay para ganho/progressão.
- `/rp duelo` — inicia duelo de roleplay.
- `/rp desenhar` — ação de roleplay de criação artística.
- `/rp escrever` — ação de roleplay de escrita.

### Economia
- `/eco apostar` — permite apostar moedas do sistema.
- `/eco saldo` — consulta saldo da carteira.
- `/eco transferir` — transfere saldo para outro membro.
- `/eco loja` — lista itens disponíveis na loja.
- `/eco comprar` — compra item da loja com saldo.
- `/eco inventario` — mostra itens possuídos.
- `/eco chuva` — distribui recompensa coletiva no chat.
- `/admin-eco set-saldo` **(staff)** — mostra o link do painel (saldo agora é ajustado pelo site, com auditoria).
- `/admin-eco loja-adicionar` **(staff)** — mostra o link do painel (loja agora é gerenciada pelo site).
- `/admin-eco loja-editar` **(staff)** — mostra o link do painel (loja agora é gerenciada pelo site).

### Play e coop
- `/play boop` — interação social rápida entre membros.
- `/play minigames` — abre minigames disponíveis.
- `/play duelo` — duelo de gameplay entre usuários.
- `/play coop boss` — inicia encontro cooperativo contra boss.
- `/play coop ritual` — inicia atividade cooperativa de ritual.
- `/play coop raid` — inicia raid cooperativa.
- `/play coop expedition` — inicia expedição cooperativa.

### VIP
- `/vip customizar` — permite personalizar recursos de VIP do próprio usuário.
- `/admin vip setar_cargos` **(staff)** — configura cargos vinculados ao sistema VIP.
- `/admin vip setar_intervalo` **(staff)** — define intervalo/frequência de benefícios VIP.
- `/admin vip setar_prefixo` **(staff)** — configura prefixo visual para usuários VIP.

### Moderação
- `/warn` **(staff)** — aplica advertência disciplinar a membro.
- `/ban` **(staff)** — bane membro do servidor.
- `/notas_add` **(staff)** — adiciona nota interna de moderação em usuário.
- Aprovação de fichas: use os botões do fluxo atual da Portaria; bypasses de contas são gerenciados no painel Web.
- `/chat_analisar_membro` **(staff)** — analisa histórico de mensagens de um membro.
- `/chat_resumir` **(staff)** — gera resumo de conversa/canal para suporte da moderação.

### Segurança
- `/security whitelist_add` **(staff)** — adiciona item à whitelist de segurança.
- `/security whitelist_remove` **(staff)** — remove item da whitelist.
- `/security whitelist_list` **(staff)** — lista itens atualmente permitidos na whitelist.
- `/security pendencias` **(staff)** — mostra pendências/incidentes de segurança para tratamento.

### Utilitários
- `/call_titio` — aciona utilitário rápido do bot para suporte.
- `/temp_role` **(staff)** — atribui cargo temporário para um membro.
- `/recordes` — exibe recordes/rankings registrados.
- `/recorde_adicionar_blacklist` **(staff)** — adiciona item/usuário à blacklist de recordes.
- `/coddy falar` **(staff)** — envia mensagem pelo bot em canal alvo.
- `/coddy status` **(staff)** — altera/consulta status operacional do bot.

### Relatórios
- `/relatorios atividades_em_alta` **(staff)** — mostra atividades/canais com maior movimento.
- `/relatorios relatorio_atividades` **(staff)** — gera relatório consolidado de atividades.
- `/relatorios portaria` **(staff)** — gera relatório específico do fluxo de portaria.

### Formulários
- `/formulario publicar` **(staff)** — publica formulário para coleta de respostas.
- `/formulario criar` **(staff)** — cria novo formulário.
- `/formulario listar` **(staff)** — lista formulários cadastrados.
- A configuração de canais, resultados e feedback da Portaria é administrada no painel Web.
- `/formulario editar` **(staff)** — edita formulário existente.
- `/formulario auditar_ficha_portaria` **(staff)** — audita fichas/respostas da portaria.

### Backup, migração e recuperação
- `/backup listar` **(staff)** — lista backups disponíveis e indica o painel Web para geração e periodicidade.
- Geração manual, configuração de backups automáticos e restauração estrutural são iniciadas no painel Web do Coddy.
- `/migrate permissoes canais` **(staff)** — migra permissões de canais para padrão atual.
- `/importar warns` **(staff)** — importa advertências de base legada.
- `/recover cargos` **(staff)** — recupera cargos de membros após incidentes/migração.

### Administração geral (`/admin`)
- `/admin conectar_conta` **(staff/admin)** — vincula conta externa/serviço ao bot.
- `/admin mensagens_servidor` **(staff/admin)** — mostra o link do painel (mensagem de aniversário em Automações).
- `/admin configurar-servidor` **(staff/admin)** — mostra se economia e IA estão ativas; para mudar, aponta para o painel.
- `/admin logs` **(staff/admin)** — configura/consulta canais e tipos de logs.
- `/admin config_ia` **(staff/admin)** — ajusta parâmetros de recursos de IA.
- `/admin set_token_ia` **(staff/admin)** — define token/chave de integração de IA.
- `/admin set_admins_ia` **(staff/admin)** — define administradores autorizados para comandos de IA.
- `/admin cores_staff` **(staff/admin)** — configura cores/cargos visuais da staff.
- `/admin adicionar-cargo-todos` **(staff/admin)** — adiciona um cargo para todos os membros elegíveis.
- `/admin atualizar-comandos` **(staff/admin)** — força atualização/sincronização dos slash commands.

#### Subcomandos administrativos
- `/admin canais setar_ia` **(staff/admin)** — define canais usados pelos recursos de IA.
- `/admin canais setar_aniversario` **(staff/admin)** — mostra o link do painel (Canais).
- `/admin cargos setar` **(staff/admin)** — configura cargos operacionais usados pelo bot.
- `/admin portaria setar` **(staff/admin)** — configura canais/cargos/regras da portaria.
- `/admin bump setar_warn` **(staff/admin)** — mostra o link do painel (Bump).
- `/admin bump setar_reward` **(staff/admin)** — mostra o link do painel (Bump).
- `/admin bump setar_mensal` **(staff/admin)** — mostra o link do painel (Bump).
- `/admin staff registrar` **(staff/admin)** — registra membro como staff no sistema.
- `/admin staff remover` **(staff/admin)** — remove membro do cadastro de staff.
- `/admin auto-cargos configurar` **(staff/admin)** — mostra o link do painel (Cargos automáticos).
- `/admin moderacao_colaborativa setar` **(staff/admin)** — configura sistema de moderação colaborativa.
- `/admin hashtags status` **(staff/admin)** — mostra status do sistema de hashtags.
- `/admin hashtags ativar` **(staff/admin)** — mostra o link do painel (Automações).
- `/admin hashtags setar_canais` **(staff/admin)** — mostra o link do painel (Automações).
- `/admin hashtags setar_cargo_autor` **(staff/admin)** — mostra o link do painel (Automações).
- `/admin hashtags limpar_cargo_autor` **(staff/admin)** — mostra o link do painel (Automações).
- `/admin hashtags mapear` **(staff/admin)** — mostra o link do painel (Automações).
- `/admin hashtags desmapear` **(staff/admin)** — mostra o link do painel (Automações).
- `/admin threads status_restricao_autor` **(staff/admin)** — mostra estado da restrição de autor em threads.
- `/admin threads ativar_restricao_autor` **(staff/admin)** — mostra o link do painel (Automações).
- `/admin threads setar_foruns_restritos` **(staff/admin)** — mostra o link do painel (Automações).
- `/admin threads limpar_foruns_restritos` **(staff/admin)** — mostra o link do painel (Automações).
- `/admin configuracoes listar` **(staff/admin)** — lista configuração persistida por categoria.

### Categorias aceitas em `/admin configuracoes listar`
- `portaria`
- `vip`
- `bump`
- `aniversário`
- `IA`
- `auto-cargos`
- `moderação colaborativa`
- `cargos de staff`
- `XP`

### Observações
- Alguns comandos exigem permissões de staff/admin.
- Use o autocomplete do Discord para ver os parâmetros disponíveis de cada comando.
