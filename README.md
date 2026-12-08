# svc-bot-teams

Bot do Microsoft Teams que retorna ao colaborador os chamados que ele abriu no GLPI.

## Estado atual

| Etapa | Situação |
|---|---|
| Cliente da API REST do GLPI (`src/svc_bot_teams/glpi`) | Pronto, com testes |
| CLI de verificação (`glpi-check`) | Pronto |
| Bot do Teams (mensagens, Adaptive Cards) | Próxima etapa |
| Notificações proativas | Depois |

## Requisitos

- Python 3.11+
- GLPI com a API REST ativa (Configurar > Geral > API), um **App-Token** e um
  **User-Token** de um usuário de serviço com perfil que enxergue os chamados.

## Instalação

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env   # depois preencha o .env
```

O `.env` está no `.gitignore`. **Nunca** versione tokens.

## Verificar a integração com o GLPI

```powershell
glpi-check joao.silva@suaempresa.com          # chamados abertos
glpi-check joao.silva@suaempresa.com --all    # inclui solucionados/fechados
```

O comando abre a sessão, mostra o perfil ativo do usuário de serviço, acha o
usuário pelo e-mail **exato** e lista os chamados dele. Códigos de saída:
`0` ok, `1` erro (config, rede ou GLPI), `2` e-mail não encontrado.

## Usar o cliente em código

```python
from svc_bot_teams.glpi import GlpiClient, load_glpi_config

async with GlpiClient(load_glpi_config()) as glpi:
    user = await glpi.find_user_by_email("joao.silva@suaempresa.com")
    if user:
        result = await glpi.list_tickets(user.id, status="open", limit=10)
        for t in result.tickets:
            print(t.id, t.status_label, t.title, t.url)
```

## Testes

```powershell
pytest
```

Os testes usam um transporte HTTP simulado: não acessam o GLPI real.

## Pontos a validar na sua instância

Estes itens dependem da versão/configuração do GLPI e foram escritos de forma
defensiva, mas confirme com `glpi-check`:

- **IDs dos campos de busca** (`types.py`): requerente=4, status=12, abertura=15,
  atualização=19, e-mail do usuário=5. Compare com
  `GET /listSearchOptions/Ticket` e `/User`.
- **Formato do status** na busca (número ou rótulo): o cliente aceita os dois.
- **Filtro `notold`**: o cliente também descarta chamados encerrados no próprio
  código, então a lista "abertos" fica correta mesmo se o GLPI ignorar o valor.

## Próximos passos

1. Bot do Teams com o Microsoft 365 Agents SDK (Python) + Agents Toolkit.
2. Registro do bot (app Entra single-tenant + Azure Bot / Teams Developer Portal).
3. Adaptive Cards para a lista e o detalhe dos chamados.
4. Hospedagem e notificações proativas.
