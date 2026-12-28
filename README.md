# Coddy

Bot e plataforma de gestão para comunidades no Discord, criado pela [BraFurries](https://brafurries.com.br). A equipe configura tudo pelo navegador, e o Coddy aplica no servidor.

> **English:** Coddy is a Discord bot with its own web dashboard for protecting, organizing and engaging communities. Built with Python and discord.py.

**Python 3.12 · discord.py · MariaDB · OpenAI · Docker · GitHub Actions**

[Site](https://coddy.brafurries.com.br) · [Adicionar ao Discord](https://discord.com/oauth2/authorize?client_id=1106756281420759051) · [Comandos](docs/comandos.md)

![Painel de controle do Coddy](docs/images/painel-de-controle.webp)

## O que ele faz

- **Proteção:** controle de entrada com formulário, anti-spam, moderação, logs e backup da estrutura do servidor.
- **Engajamento:** XP por texto e voz, níveis com recompensas, economia, sorteios, minigames e benefícios VIP.
- **Automação:** mensagens agendadas, cargos automáticos e temporários, formulários, webhooks e temas programados.
- **IA opcional:** conversa com membros, resumo para a moderação e apoio à análise de entradas.

| Controle de entrada | Sistema de níveis |
|---|---|
| ![Formulário de entrada](docs/images/controle-de-entrada.webp) | ![Curva de níveis](docs/images/sistema-de-niveis.webp) |

*As telas usam dados fictícios.*

## Arquitetura

```mermaid
flowchart LR
  Painel["Painel web"] --> API["BraFurries API"]
  API <--> Coddy["Coddy"]
  Coddy <--> Discord["Discord"]
  API --> DB[("MariaDB")]
  Coddy --> DB
```

- **A API decide e o Coddy executa.** Permissões e regras administrativas ficam na API.
- **Reconciliação:** o bot compara o estado real do servidor com o desejado e corrige diferenças, inclusive depois de ficar fora do ar.
- **Leitura incompleta não altera membros.** Se o Discord devolver uma lista parcial, ninguém é marcado como ausente.
- **O bot não altera o schema.** As migrations ficam no BraFurries-Database.

Mais detalhes em [ARCHITECTURE.md](ARCHITECTURE.md).

## Como executar

Requisitos: Python 3.12, um bot de teste no Discord e um MariaDB **isolado**, com o schema do BraFurries-Database aplicado.

```bash
git clone https://github.com/BraFurries/BraFurries-Discord.git
cd BraFurries-Discord
python -m venv .venv
source .venv/bin/activate   # no Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Crie um `.env` com valores próprios de desenvolvimento:

| Variável | Uso |
|---|---|
| `DISCORD_TOKEN` | Token do bot de teste |
| `BOT_DATABASE_HOST`, `BOT_DATABASE_NAME`, `BOT_DATABASE_USER`, `BOT_DATABASE_PASSWORD` | Banco de desenvolvimento |
| `BOT_API_BASE_URL` | Endereço da BraFurries API |
| `BOT_STATUS_API_TOKEN` | Autenticação entre a API e o bot |

No portal de desenvolvedores do Discord, ative as intents Server Members, Message Content e Presence. Depois, inicie:

```bash
python main.py
```

Nunca use o token ou o banco de produção no ambiente local.

## Testes

```bash
python -m pytest
```

São mais de 1.000 testes, que rodam sem conexão com o Discord. O CI também valida o schema em um MariaDB descartável e procura segredos no histórico.

## Documentação

- [Catálogo de comandos](docs/comandos.md)
- [Operação e deploy](docs/operacao.md)
- [Configuração do ambiente](docs/publication-runtime-config.md)

## Ecossistema

| Repositório | Papel |
|---|---|
| [BraFurries-API](https://github.com/BraFurries/BraFurries-API) | Regras de negócio, autorização e contratos (Java e Spring Boot) |
| [BraFurries-Front-End](https://github.com/BraFurries/BraFurries-Front-End) | Site, painel da plataforma e painel do Coddy (Angular) |
| [BraFurries-Discord](https://github.com/BraFurries/BraFurries-Discord) | Coddy, bot que observa e executa ações no Discord (Python) |
| [BraFurries-Database](https://github.com/BraFurries/BraFurries-Database) | Autoridade do schema e das migrations (MariaDB e Flyway) |

## Autor

Criado e mantido por [Fernando Ribeiro](https://github.com/ferlicio), fundador da BraFurries.

## Licença

[CC BY-NC-ND 4.0](LICENSE.md): uso não comercial, com atribuição e sem obras derivadas.
