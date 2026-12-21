#requires -Version 5.1
<#
.SYNOPSIS
    Backup logico compactado (pg_dump -Fc) do PostgreSQL com retencao e teste opcional de restore.
.PARAMETER RetencaoDias
    Numero de dias para reter arquivos em ./backups (padrao: 7).
.PARAMETER TestarRestore
    Cria banco temporario mineracao_fb_restore_check, executa pg_restore, compara
    COUNT(*) em ofertas com o banco principal e apaga o banco temporario no bloco finally.
#>

param(
    [int]$RetencaoDias = 7,
    [switch]$TestarRestore
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Invoke-PostgresSh {
    param([Parameter(Mandatory = $true)][string]$Script)
    $lf = ($Script -replace "`r", "") + "`n"
    $b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($lf))
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        return (& docker compose exec -T postgres sh -c "echo $b64 | base64 -d | sh")
    }
    finally {
        $ErrorActionPreference = $prev
    }
}

$raiz = Split-Path -Parent $PSScriptRoot
$dirBackups = Join-Path $raiz "backups"
if (-not (Test-Path $dirBackups)) {
    New-Item -ItemType Directory -Path $dirBackups | Out-Null
}

$carimbo = Get-Date -Format "yyyyMMdd_HHmm"
$arquivoLocal = Join-Path $dirBackups ("backup_mineracao_{0}.dump" -f $carimbo)
$arquivoContainer = "/tmp/backup_mineracao.dump"

try {
    Write-Host "Gerando pg_dump -Fc dentro do conteiner postgres..." -ForegroundColor Cyan
    $dumpScript = @'
set -eu
pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f /tmp/backup_mineracao.dump
'@
    Invoke-PostgresSh -Script $dumpScript | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "pg_dump falhou com codigo $LASTEXITCODE."
    }

    Write-Host ("Copiando dump para {0}..." -f $arquivoLocal) -ForegroundColor Cyan
    & docker compose cp ("postgres:{0}" -f $arquivoContainer) $arquivoLocal
    if ($LASTEXITCODE -ne 0) {
        throw "docker compose cp falhou com codigo $LASTEXITCODE."
    }

    $tamanhoBytes = (Get-Item $arquivoLocal).Length
    if ($tamanhoBytes -le 0) {
        throw "Arquivo de backup vazio: $arquivoLocal"
    }
    Write-Host ("Backup concluido: {0} ({1:N2} MB)" -f $arquivoLocal, ($tamanhoBytes / 1MB)) -ForegroundColor Green

    if ($TestarRestore) {
        try {
            Write-Host "Testando restore no banco temporario mineracao_fb_restore_check..." -ForegroundColor Cyan
            $criarDbScript = @'
set -eu
psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1 <<'SQL'
DROP DATABASE IF EXISTS mineracao_fb_restore_check;
CREATE DATABASE mineracao_fb_restore_check;
SQL
'@
            Invoke-PostgresSh -Script $criarDbScript | Out-Null
            if ($LASTEXITCODE -ne 0) {
                throw "Falha ao criar banco temporario mineracao_fb_restore_check."
            }

            $restoreScript = @'
set -eu
pg_restore -U "$POSTGRES_USER" -d mineracao_fb_restore_check --no-owner --no-acl /tmp/backup_mineracao.dump
'@
            Invoke-PostgresSh -Script $restoreScript | Out-Null
            if ($LASTEXITCODE -ne 0) {
                throw "pg_restore falhou com codigo $LASTEXITCODE."
            }

            $contarScript = @'
set -eu
orig=$(psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -At <<'SQL'
SELECT COUNT(*) FROM ofertas;
SQL
)
rest=$(psql -U "$POSTGRES_USER" -d mineracao_fb_restore_check -v ON_ERROR_STOP=1 -At <<'SQL'
SELECT COUNT(*) FROM ofertas;
SQL
)
printf '%s|%s\n' "$orig" "$rest"
'@
            $contagemLinha = (Invoke-PostgresSh -Script $contarScript | Select-Object -Last 1)
            if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($contagemLinha)) {
                throw "Falha ao comparar contagem de ofertas apos restore."
            }
            $pares = $contagemLinha.Trim() -split "\|", 2
            $origCount = $pares[0].Trim()
            $restCount = if ($pares.Length -gt 1) { $pares[1].Trim() } else { "" }

            Write-Host ("  ofertas original = {0} | restore = {1}" -f $origCount, $restCount)
            if ($origCount -ne $restCount) {
                throw ("Contagem divergente apos restore: original={0}, restore={1}" -f $origCount, $restCount)
            }
            Write-Host "Teste de restore validado com sucesso." -ForegroundColor Green
        }
        finally {
            Write-Host "Removendo banco temporario mineracao_fb_restore_check..." -ForegroundColor DarkGray
            $dropScript = @'
psql -U "$POSTGRES_USER" -d postgres <<'SQL'
DROP DATABASE IF EXISTS mineracao_fb_restore_check;
SQL
'@
            Invoke-PostgresSh -Script $dropScript | Out-Null
        }
    }

    if ($RetencaoDias -gt 0) {
        $limite = (Get-Date).AddDays(-$RetencaoDias)
        $antigos = Get-ChildItem -Path $dirBackups -Filter "backup_mineracao_*.dump" -File | Where-Object { $_.LastWriteTime -lt $limite }
        foreach ($item in $antigos) {
            Remove-Item -Path $item.FullName -Force
            Write-Host ("Removido backup expirado: {0}" -f $item.Name) -ForegroundColor DarkGray
        }
    }
}
finally {
    $limparDumpScript = @'
rm -f /tmp/backup_mineracao.dump
'@
    Invoke-PostgresSh -Script $limparDumpScript 2>$null | Out-Null
}
