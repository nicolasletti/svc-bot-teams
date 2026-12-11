# Avisos de chamados do GLPI no Teams

**Cada técnico de TI recebe no Microsoft Teams, em cerca de um minuto, os chamados atribuídos a ele.**

## O que faz

Um programa em Python consulta o GLPI a cada 60 segundos. Quando encontra um chamado novo na
lista de um técnico, envia um cartão para o chat dele no Teams, por meio de um fluxo do
Workflows (Power Automate).

O cartão traz quem abriu o chamado, número e título, categoria, status, data de abertura, o
início da descrição e um botão que abre o chamado no GLPI.

- **Só lê o GLPI:** nenhum chamado é criado ou alterado.
- **Só abre conexões de saída:** nada da rede interna fica exposto na internet.
- **Sem instalação para os técnicos:** o cartão chega pelo bot do Workflows, que já existe no
  Teams.
- **Envio em um só sentido:** a resposta ao chamado continua sendo feita no GLPI.

## Fluxo de utilização

```mermaid
flowchart TD
    A(["Chamado atribuído a um técnico"])
    B["Consulta ao GLPI<br/>a cada 60 segundos"]
    C{"É novidade para<br/>esse técnico?"}
    N["Nenhuma ação"]

    subgraph envio["Preparação e envio"]
        D["Lê categoria e descrição"]
        E["Monta o cartão e envia ao Workflows"]
        F{"O Workflows<br/>aceitou?"}
        R["Nova tentativa na próxima consulta"]
        G["Registra como enviado"]
    end

    H["O técnico recebe o cartão no Teams"]
    I(["Abre o chamado no GLPI"])

    A --> B --> C
    C -- "Não" --> N
    C -- "Sim" --> D --> E --> F
    F -- "Não" --> R
    F -- "Sim" --> G
    F -- "Sim" --> H --> I

    classDef marco fill:#2F3437,stroke:#2F3437,stroke-width:1.5px,color:#FFFFFF
    classDef passo fill:#FFFFFF,stroke:#8C959F,stroke-width:1px,color:#1F2328
    classDef decisao fill:#FFF7F2,stroke:#D9570D,stroke-width:1.5px,color:#1F2328
    classDef secundario fill:#F3F4F6,stroke:#8C959F,stroke-width:1px,color:#4B535C
    classDef destaque fill:#C94F0A,stroke:#C94F0A,stroke-width:1.5px,color:#FFFFFF
    class A,I marco
    class B,D,E,G passo
    class C,F decisao
    class N,R secundario
    class H destaque
    style envio fill:transparent,stroke:#8C959F,stroke-width:1px
```

Na primeira consulta de cada técnico, os chamados que ele já tem são apenas registrados, para
não gerar uma enxurrada de avisos.

## Componentes

| Componente | Papel |
| --- | --- |
| GLPI (API REST) | Origem dos chamados, grupos e usuários |
| `glpi-watch` (Python 3.11+) | Consulta, detecta novidades, monta o cartão e envia |
| SQLite | Lembra quais chamados já foram avisados a cada técnico |
| Workflows (Power Automate) | Recebe o pedido e posta o cartão |
| Microsoft Teams | Onde o técnico recebe o aviso |
| Agendador de Tarefas do Windows | Mantém o programa rodando no servidor |

Bibliotecas usadas: [httpx](https://www.python-httpx.org/),
[python-dotenv](https://pypi.org/project/python-dotenv/) e
[truststore](https://pypi.org/project/truststore/). Para os testes, pytest e pytest-asyncio.

## Começando

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Copie `.env.example` para `.env` e preencha. Depois:

| Comando | Para quê |
| --- | --- |
| `.\.venv\Scripts\glpi-check.exe <email>` | Testar o acesso ao GLPI |
| `.\.venv\Scripts\glpi-teams-test.exe --to <email>` | Enviar um cartão de teste |
| `.\.venv\Scripts\glpi-watch.exe --once` | Fazer uma consulta, com envio |
| `.\.venv\Scripts\python.exe -m pytest` | Rodar os testes |

> Os avisos vão para **todos os membros** do grupo configurado. Antes de rodar o `glpi-watch`,
> use um grupo de teste.

## Documentação

A [documentação técnica](docs/documentacao-tecnica.md) explica a preparação do GLPI, a criação
do fluxo, a instalação no servidor, a operação, a solução de problemas e a segurança.

## Situação

Em teste: o envio já funcionou de ponta a ponta no computador de desenvolvimento. A instalação
no servidor ainda não foi feita.
