# Avisos de chamados do GLPI no Teams: documentação técnica

Programa em Python que consulta o GLPI e avisa, no Teams, o técnico de TI a quem um
chamado foi atribuído. O envio é feito por um fluxo do Workflows (Power Automate).

```
GLPI  <--(consulta a cada 60 s)--  glpi-watch  --(POST HTTPS)-->  Workflows  -->  Teams
        API REST, só leitura        servidor interno                              chat do técnico
```

## Situação

| Parte | Situação |
| --- | --- |
| Consulta ao GLPI e detecção de atribuição | Testadas na instância da empresa |
| Envio pelo Workflows | Testado em 10/12/2026: um chamado novo gerou o cartão no Teams |
| Cartão | Visual atual aprovado no Teams (tema escuro) com dados fictícios |
| Categoria e descrição no cartão | Leitura conferida no GLPI; envio com um chamado real ainda não repetido |
| Instalação como Tarefa Agendada | Script apenas simulado (`-WhatIf`) |

## Regras de aviso

O programa guarda, por técnico, quais chamados abertos já foram avisados
(`data/notifications.db`).

- Avisa: chamado novo na lista de abertos do técnico (atribuição ou reatribuição).
- Avisa de novo: chamado que saiu da lista e voltou.
- Não avisa: chamados que o técnico já tinha na primeira consulta; mudanças de status ou
  comentários; chamado atribuído só a um grupo; chamado atribuído e solucionado entre duas
  consultas.
- Um aviso só é marcado como entregue depois que o Workflows o aceita. Se o envio falhar,
  ele é repetido no ciclo seguinte.
- "Aceito" não é "entregue": se o fluxo falhar depois de receber, o programa não fica
  sabendo. Confira o histórico de execuções do fluxo.

Apagar `data/notifications.db` faz o programa recomeçar: os chamados atuais são registrados
sem aviso.

## Estrutura do código

| Caminho | Função |
| --- | --- |
| `src/svc_bot_teams/glpi/client.py` | Cliente da API REST do GLPI (somente requisições GET) |
| `src/svc_bot_teams/glpi/text.py` | Converte a descrição (HTML) em texto simples |
| `src/svc_bot_teams/glpi/config.py` | Lê a configuração do GLPI |
| `src/svc_bot_teams/watcher.py` | Detecta chamados novos e guarda o que já foi avisado |
| `src/svc_bot_teams/teams.py` | Monta o cartão e envia ao fluxo |
| `src/svc_bot_teams/avatar.py` | Desenha o círculo com as iniciais do colaborador |
| `src/svc_bot_teams/watch.py` | Comando `glpi-watch`: laço de consulta, envio e log |
| `src/svc_bot_teams/glpi/check.py` | Comando `glpi-check`: testa o acesso ao GLPI |
| `src/svc_bot_teams/teams_test.py` | Comando `glpi-teams-test`: testa o fluxo |
| `src/svc_bot_teams/assets/` | Imagens do cabeçalho do cartão |
| `scripts/instalar-tarefa.ps1` | Instala como Tarefa Agendada no Windows |

## O que o cartão mostra

1. Cabeçalho "Chamado atribuído".
2. **Colaborador** (o requerente), com um círculo com as iniciais.
3. Número e título, **categoria**, status e data de abertura.
4. **Descrição** em texto simples: no máximo 8 linhas ou 500 caracteres, sem imagens e sem
   formatação.
5. Botão **Abrir chamado**.

Categoria e descrição são lidas só para os chamados que vão ser avisados. Se essa leitura
falhar, o aviso é enviado sem elas e o log registra o motivo.

## Preparar o GLPI

1. Em **Configurar > Geral > API**, habilite a API REST e crie um cliente da API. Anote o
   **App-Token**.
2. Crie um usuário de serviço com um perfil **somente de leitura**, que enxergue os chamados,
   usuários e grupos. Gere o **token de API** dele.
3. Anote o **ID do grupo** da TI (aparece no título da tela do grupo).
4. Confira se os técnicos têm e-mail cadastrado. Quem não tem não recebe avisos.

## Configuração (`.env`)

Copie `.env.example` para `.env`. O arquivo tem segredos e não vai para o Git.

| Variável | Obrigatória | Conteúdo |
| --- | --- | --- |
| `GLPI_URL` | Sim | Endereço do GLPI |
| `GLPI_APP_TOKEN` | Sim | App-Token do cliente da API |
| `GLPI_USER_TOKEN` | Sim | Token de API do usuário de serviço |
| `GLPI_TECH_GROUP_ID` | Sim | ID do grupo que recebe os avisos |
| `GLPI_TECH_GROUP` | Não | Nome completo do grupo, se não usar o ID |
| `TEAMS_WORKFLOW_URL` | Sim, para enviar | URL do gatilho do fluxo (**segredo**) |
| `POLL_INTERVAL_SECONDS` | Não | Intervalo entre consultas (padrão 60, mínimo 15) |
| `NOTIFY_DB_PATH` | Não | Padrão `data/notifications.db`. Use `/` e não use aspas |
| `GLPI_CA_BUNDLE` | Não | Arquivo `.pem` da autoridade certificadora interna |
| `GLPI_USE_SYSTEM_CERTS` | Não | `true` usa os certificados do Windows |
| `GLPI_VERIFY_TLS` | Não | `false` desliga a validação. **Só em teste** |

## Criar o fluxo no Workflows

Os nomes podem variar um pouco conforme o idioma e a versão.

1. No Teams, abra **Workflows** e crie um fluxo em branco com o gatilho **"Quando uma
   solicitação de webhook do Teams for recebida"**. Em *Quem pode disparar*, escolha
   **Qualquer pessoa** (o programa não envia token da Microsoft).
2. Recomendado: adicione uma **Condição** para só aceitar destinatários da TI. Na esquerda,
   a expressão abaixo; compare com `true`:
   ```
   contains(createArray('tecnico1@empresa.com','tecnico2@empresa.com'), toLower(triggerBody()?['recipient']))
   ```
   Os e-mails da lista devem estar em minúsculas.
3. No ramo verdadeiro, adicione **"Postar cartão em um chat ou canal"**:

   | Campo | Valor |
   | --- | --- |
   | Postar como | Flow bot |
   | Postar em | Chat com o Flow bot |
   | Destinatário | expressão `triggerBody()?['recipient']` |
   | Cartão adaptável | expressão `string(triggerBody()?['attachments']?[0]?['content'])` |

   Insira as expressões pelo botão **fx**. Coladas como texto, o fluxo falha com
   *"message body is invalid JSON"*.

4. Salve. Copie o campo **URL HTTP** de dentro do gatilho (não o endereço da barra do
   navegador) para `TEAMS_WORKFLOW_URL` e adicione um segundo dono ao fluxo. A URL certa
   contém `/triggers/` e `sig=`.

O que o programa envia (veja um exemplo com `glpi-teams-test --print`):

```json
{
  "type": "message",
  "attachments": [
    { "contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": null, "content": {} }
  ],
  "recipient": "tecnico@empresa.com",
  "ticket_id": 23,
  "title": "Título do chamado",
  "url": "https://glpi.exemplo/front/ticket.form.php?id=23",
  "technician": "Nome do Técnico"
}
```

`type` e `attachments` são o
[formato documentado do gatilho](https://learn.microsoft.com/en-us/connectors/teams/). Os
demais campos são nossos; o fluxo os aceitou no teste de 10/12/2026.

Limites publicados pela Microsoft: mensagem de até cerca de 28 KB e 25 chamadas do Flow bot a
cada 5 minutos por conexão. O nosso envio tem cerca de 14 KB, e 16 KB com os textos no
máximo.

## Instalar para desenvolvimento

Requer Python 3.11 ou superior.

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Os testes simulam o GLPI e o Workflows; não precisam de rede nem de `.env`.

## Comandos

| Comando | Para quê |
| --- | --- |
| `glpi-check <email> [--all]` | Testar o acesso ao GLPI e listar chamados de uma pessoa |
| `glpi-teams-test --to <email>` | Enviar um cartão de teste, sem consultar o GLPI |
| `glpi-teams-test --print [--card]` | Mostrar o JSON enviado (ou só o cartão) |
| `glpi-watch --console` | Ensaio: mostra os avisos na tela, sem enviar |
| `glpi-watch --once` | Uma consulta, com envio |
| `glpi-watch [--log-file caminho]` | Execução contínua |

Os comandos ficam em `.venv\Scripts\`.

`--console` também marca os avisos como entregues. Para ensaiar sem afetar o envio real, use
outro `NOTIFY_DB_PATH`.

### Teste de ponta a ponta

1. `glpi-teams-test --to seu.email@empresa.com` e confirme que o cartão chegou.
2. `glpi-watch --once` (a primeira execução só registra os chamados atuais).
3. Atribua um chamado de teste a um técnico.
4. `glpi-watch --once` de novo: o cartão deve chegar.

Atenção: os avisos vão para todos os membros do grupo configurado. Para testar só com você,
crie no GLPI um grupo de teste com o seu usuário e, antes dos comandos, defina na mesma
janela do PowerShell (trocando `0` pelo ID do grupo):

```powershell
$env:GLPI_TECH_GROUP_ID = "0"
```

```powershell
$env:NOTIFY_DB_PATH = "data\teste.db"
```

Essas variáveis valem só nessa janela e têm prioridade sobre o `.env`.

## Instalar no servidor (Windows)

Antes:

- Python 3.11 ou superior instalado **para todos os usuários**.
- Projeto fora de `C:\Users` (por exemplo, `C:\svc-bot-teams`).
- Acesso ao GLPI e saída HTTPS para a internet. Com proxy, defina `HTTPS_PROXY` como
  variável de ambiente do sistema.
- Se usar `GLPI_CA_BUNDLE`, deixe o arquivo dentro da pasta do projeto.

```powershell
git clone https://github.com/nicolasletti/svc-bot-teams.git C:\svc-bot-teams
```

```powershell
cd C:\svc-bot-teams
```

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\python.exe -m pip install -e .
```

Preencha o `.env`, teste com `.\.venv\Scripts\glpi-watch.exe --once` e instale a tarefa em um
PowerShell **como Administrador**:

```powershell
powershell -ExecutionPolicy Bypass -File C:\svc-bot-teams\scripts\instalar-tarefa.ps1
```

A tarefa `glpi-watch-teams` roda na conta "Serviço Local", inicia com o Windows e é
retomada em até 5 minutos se o programa cair. O script também restringe quem lê o `.env`.

Não deixe o `glpi-watch` rodando em outra máquina ao mesmo tempo: os avisos chegariam em
dobro.

## Operação

Acompanhar o log (`logs\glpi-watch.log`, até 5 arquivos de 1 MB):

```powershell
Get-Content C:\svc-bot-teams\logs\glpi-watch.log -Wait -Tail 20
```

Pausar (desabilite antes de parar, senão a tarefa volta em até 5 minutos):

```powershell
Disable-ScheduledTask -TaskName glpi-watch-teams
```

```powershell
Stop-ScheduledTask -TaskName glpi-watch-teams
```

Retomar:

```powershell
Enable-ScheduledTask -TaskName glpi-watch-teams
```

```powershell
Start-ScheduledTask -TaskName glpi-watch-teams
```

Atualizar: pause a tarefa, rode `git pull` e `pip install -e .`, e retome. Mudanças no
`.env` também só valem depois de parar e iniciar.

Remover a tarefa (não apaga arquivos):

```powershell
powershell -ExecutionPolicy Bypass -File C:\svc-bot-teams\scripts\instalar-tarefa.ps1 -Remove
```

Não há alerta automático se o programa parar. Verifique o log periodicamente.

**Ao trocar o perfil ou as permissões do usuário de serviço**, pause a tarefa, apague
`data\notifications.db` e retome. Se o usuário passar um tempo sem enxergar os chamados, o
programa os esquece e avisaria todos de novo quando voltasse a enxergar. Confira também se o
perfil vale para as subentidades.

A lista de membros do grupo é lida em uma única página (padrão da API do GLPI: 50 itens).
Para grupos maiores será preciso ajustar o código.

## Solução de problemas

| Mensagem ou sintoma | Causa provável |
| --- | --- |
| `ERROR_GLPI_LOGIN_USER_TOKEN` | Token do usuário inválido ou usuário inativo |
| Página 404 do GLPI | `GLPI_URL` errado |
| `CERTIFICATE_VERIFY_FAILED` | Use `GLPI_CA_BUNDLE` ou `GLPI_USE_SYSTEM_CERTS=true` |
| Grupo não encontrado | A busca é pelo **Nome**, não pelo Código; prefira o ID |
| `Defina TEAMS_WORKFLOW_URL` | Falta a URL no `.env` |
| `o Workflows respondeu HTTP 405` | A URL no `.env` é a do navegador, não a do gatilho |
| `o Workflows respondeu HTTP 4xx` | URL antiga, gatilho que não aceita "Qualquer pessoa" ou formato recusado |
| `message body is invalid JSON` no fluxo | Expressão do cartão colada como texto; insira pelo botão **fx** |
| Fluxo aceita e nada chega | Veja o histórico de execuções do fluxo e se o app Workflows está liberado no Teams |
| `não tem e-mail cadastrado` | Complete o e-mail do técnico no GLPI |
| `NOTIFY_DB_PATH tem um caractere inválido` | Caminho com `\` entre aspas no `.env`; use `/` sem aspas |

## Segurança

- **URL do fluxo:** com "Qualquer pessoa", a URL é a única proteção. Quem a tiver pode enviar
  cartões. Se vazar, recrie o gatilho e atualize o `.env`. A condição de destinatários limita
  o alcance, mas não impede um cartão falso para a própria TI.
- **Dados enviados:** nome e e-mail do técnico; número, título, categoria, status, data e link
  do chamado; nome do requerente; **início da descrição** (até 500 caracteres). Comentários e
  anexos não são enviados. O histórico do fluxo fica
  [armazenado por 30 dias](https://learn.microsoft.com/en-us/power-automate/limits-and-config).
- **Descrição:** é texto livre. Se alguém escrever uma senha ou um dado pessoal no chamado,
  isso vai para o cartão e para o histórico do fluxo.
- **Logs:** contêm título do chamado e nomes. Não contêm a descrição, tokens nem a URL do
  fluxo.
- **GLPI:** o programa só faz leituras; mesmo assim, use um perfil somente de leitura.
- **Texto dos usuários:** título, descrição e nome aparecem como texto puro, sem Markdown,
  para ninguém esconder um link dentro do aviso.

## Pendências antes de produção

- [x] Criar o fluxo e fazer o teste de ponta a ponta.
- [ ] Repetir o teste de ponta a ponta com o cartão atual (categoria e descrição).
- [ ] Conferir o cartão no tema claro do Teams (o rótulo amarelo pode perder contraste).
- [ ] Adicionar no fluxo a condição que só aceita e-mails da TI.
- [ ] Remover `GLPI_VERIFY_TLS=false` e configurar o certificado.
- [ ] Trocar o perfil Admin do usuário de serviço por um somente de leitura.
- [ ] Adicionar um segundo dono ao fluxo.
- [ ] Voltar `GLPI_TECH_GROUP_ID` para o grupo da TI e remover o `NOTIFY_DB_PATH` de teste
      do `.env`.
- [ ] Excluir o aplicativo criado no Entra ID para o bot que não foi usado e remover
      `CLIENT_ID`, `CLIENT_SECRET` e `TENANT_ID` do `.env`.
- [ ] Obter a aprovação do gestor para instalar no servidor.
