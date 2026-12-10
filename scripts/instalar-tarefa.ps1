<#
.SYNOPSIS
    Registra o glpi-watch como Tarefa Agendada do Windows (para o servidor).

.DESCRIPTION
    A tarefa inicia junto com o Windows e roda na conta "Serviço Local", sem ninguém
    logado. A cada 5 minutos o Agendador tenta iniciá-la de novo: se o programa já está
    rodando, nada acontece; se ele caiu, volta. Os logs ficam em logs\glpi-watch.log.

    Antes de rodar, no servidor:
      1. Python 3.11+ instalado "para todos os usuários".
      2. Projeto fora de C:\Users (ex.: C:\svc-bot-teams).
      3. python -m venv .venv ; .\.venv\Scripts\python.exe -m pip install -e .
      4. .env preenchido e testado com: .\.venv\Scripts\glpi-watch.exe --once

    O script também ajusta as permissões: o Serviço Local lê o projeto e grava só em
    data\ e logs\; o .env passa a ser legível apenas por ele, pelos administradores,
    pelo sistema e por quem instalou.

.EXAMPLE
    .\scripts\instalar-tarefa.ps1 -WhatIf
    Mostra o que seria feito, sem alterar nada.

.EXAMPLE
    .\scripts\instalar-tarefa.ps1
    Instala e inicia (PowerShell como Administrador).

.EXAMPLE
    .\scripts\instalar-tarefa.ps1 -Remove
    Para e remove a tarefa. Não apaga arquivos.
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$TaskName = 'glpi-watch-teams',
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'

$principalAtual = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
$ehAdmin = $principalAtual.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $ehAdmin -and -not $WhatIfPreference) {
    throw 'Abra o PowerShell como Administrador (ou use -WhatIf para só simular).'
}

if ($Remove) {
    if ($PSCmdlet.ShouldProcess($TaskName, 'Parar e remover a tarefa')) {
        Stop-ScheduledTask -TaskName $TaskName
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Tarefa '$TaskName' removida."
    }
    return
}

$raiz = Split-Path -Parent $PSScriptRoot
$exe = Join-Path $raiz '.venv\Scripts\glpi-watch.exe'
$envFile = Join-Path $raiz '.env'
$venvCfg = Join-Path $raiz '.venv\pyvenv.cfg'

if (-not (Test-Path $exe)) { throw "Não achei $exe. Crie o .venv e instale o projeto (veja Get-Help)." }
if (-not (Test-Path $envFile)) { throw "Não achei $envFile. Copie o .env.example e preencha." }

# A conta Serviço Local não alcança um Python instalado dentro do perfil de um usuário.
$pythonHome = (Get-Content $venvCfg | Where-Object { $_ -match '^home\s*=' }) -replace '^home\s*=\s*', ''
if ($pythonHome -like "$env:SystemDrive\Users\*") {
    $aviso = "O Python do .venv está em $pythonHome (só para um usuário). " +
        "Instale o Python 'para todos os usuários' e recrie o .venv."
    if ($WhatIfPreference) { Write-Warning $aviso } else { throw $aviso }
}

# --- Permissões (SIDs, para funcionar em Windows em qualquer idioma) ---
$servicoLocal = '*S-1-5-19'
foreach ($pasta in 'data', 'logs') {
    $caminho = Join-Path $raiz $pasta
    if (-not (Test-Path $caminho)) { New-Item -ItemType Directory -Path $caminho | Out-Null }
}
if ($PSCmdlet.ShouldProcess($raiz, 'Dar leitura ao Serviço Local e escrita em data\ e logs\')) {
    icacls $raiz /grant "${servicoLocal}:(OI)(CI)(RX)" /Q | Out-Null
    if ($LASTEXITCODE) { throw "icacls falhou em $raiz" }
    foreach ($pasta in 'data', 'logs') {
        icacls (Join-Path $raiz $pasta) /grant "${servicoLocal}:(OI)(CI)(M)" /Q | Out-Null
        if ($LASTEXITCODE) { throw "icacls falhou em $pasta" }
    }
}
if ($PSCmdlet.ShouldProcess($envFile, 'Restringir quem lê o .env (tem tokens e a URL do fluxo)')) {
    $eu = '*' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    icacls $envFile /inheritance:r /grant:r '*S-1-5-32-544:(F)' '*S-1-5-18:(F)' "${eu}:(F)" "${servicoLocal}:(R)" /Q | Out-Null
    if ($LASTEXITCODE) { throw "icacls falhou em $envFile" }
}

# --- Tarefa ---
$acao = New-ScheduledTaskAction -Execute $exe -Argument '--log-file logs\glpi-watch.log' -WorkingDirectory $raiz
$gatilhos = @(
    New-ScheduledTaskTrigger -AtStartup
    New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)
)
$conta = New-ScheduledTaskPrincipal -UserId 'S-1-5-19' -LogonType ServiceAccount
$opcoes = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

if ($PSCmdlet.ShouldProcess($TaskName, 'Registrar e iniciar a tarefa')) {
    Register-ScheduledTask -TaskName $TaskName -Action $acao -Trigger $gatilhos -Principal $conta `
        -Settings $opcoes -Description 'Avisa no Teams os chamados do GLPI atribuídos à TI.' -Force | Out-Null
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "Tarefa '$TaskName' instalada e iniciada."
    Write-Host "Acompanhe com: Get-Content '$(Join-Path $raiz 'logs\glpi-watch.log')' -Wait -Tail 20"
}
