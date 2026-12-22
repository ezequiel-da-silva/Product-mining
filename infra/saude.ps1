#requires -Version 5.1
<#
.SYNOPSIS
    Painel rapido de saude da stack Product-mining (somente leitura, < 5s).
.DESCRIPTION
    Verifica servicos do Docker Compose, chaves operacionais no Redis e contagens
    criticas no PostgreSQL sem expor senhas em argumentos de linha de comando.
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Invoke-ComposeSh {
    param(
        [Parameter(Mandatory = $true)][string]$Service,
        [Parameter(Mandatory = $true)][string]$Script
    )
    $lf = ($Script -replace "`r", "") + "`n"
    $b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($lf))
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        return (& docker compose exec -T $Service sh -c "echo $b64 | base64 -d | sh" 2>&1)
    }
    finally {
        $ErrorActionPreference = $prev
    }
}

Write-Host "=== 1. Servicos Docker Compose ===" -ForegroundColor Cyan
$esperados = @(& docker compose config --services 2>&1 | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
if ($LASTEXITCODE -ne 0) {
    Write-Host "Falha ao listar servicos via docker compose config --services:" -ForegroundColor Red
    $esperados | ForEach-Object { Write-Host $_ }
    exit 1
}

$psRaw = & docker compose ps -a --format "{{.Service}}|{{.State}}|{{.Health}}" 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Host "Falha ao executar docker compose ps -a:" -ForegroundColor Red
    $psRaw | ForEach-Object { Write-Host $_ }
    exit 1
}

$mapaPs = @{}
foreach ($linha in $psRaw) {
    if ([string]::IsNullOrWhiteSpace($linha)) { continue }
    $partes = $linha -split "\|"
    $svc = $partes[0].Trim()
    $state = if ($partes.Length -gt 1) { $partes[1].Trim() } else { "" }
    $health = if ($partes.Length -gt 2) { $partes[2].Trim() } else { "" }
    $mapaPs[$svc] = @{ State = $state; Health = $health }
}

$foraDoNormal = @()
foreach ($svc in $esperados) {
    if (-not $mapaPs.ContainsKey($svc)) {
        Write-Host ("  [FALHA]  {0}: ausente" -f $svc) -ForegroundColor Red
        $foraDoNormal += $svc
        continue
    }
    $state = $mapaPs[$svc].State
    $health = $mapaPs[$svc].Health
    $infoHealth = if ($health) { " ($health)" } else { "" }
    $ok = ($state -eq "running") -and ([string]::IsNullOrEmpty($health) -or $health -eq "healthy")
    if ($ok) {
        Write-Host ("  [OK]     {0}: {1}{2}" -f $svc, $state, $infoHealth) -ForegroundColor Green
    } elseif ($svc -eq "ad-producer" -and $state -in @("exited", "created")) {
        Write-Host ("  [PAUSADO] {0}: {1} (sob demanda)" -f $svc, $state) -ForegroundColor Yellow
    } elseif ($state -in @("exited", "dead")) {
        Write-Host ("  [FALHA]  {0}: {1}{2}" -f $svc, $state, $infoHealth) -ForegroundColor Red
        $foraDoNormal += $svc
    } else {
        Write-Host ("  [ALERTA] {0}: {1}{2}" -f $svc, $state, $infoHealth) -ForegroundColor Yellow
        $foraDoNormal += $svc
    }
}
if ($foraDoNormal.Count -gt 0) {
    Write-Host ("Servicos fora de running/healthy: {0}" -f ($foraDoNormal -join ", ")) -ForegroundColor Red
}

Write-Host ""
Write-Host "=== 2. Chaves Redis ===" -ForegroundColor Cyan
$redisScript = @'
set -eu
REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --no-auth-warning <<'EOF'
GET sessao:estado
GET egress:pausa
TTL egress:pausa
ZCARD egress:janela
EXISTS ai_dead_letter
EOF
'@
$redisSaida = Invoke-ComposeSh -Service "redis" -Script $redisScript
if ($LASTEXITCODE -ne 0) {
    Write-Host "Falha ao consultar Redis:" -ForegroundColor Red
    $redisSaida | ForEach-Object { Write-Host $_ }
} else {
    $rotulos = @("sessao:estado", "egress:pausa", "TTL egress:pausa", "ZCARD egress:janela", "EXISTS ai_dead_letter")
    $linhasRedis = @($redisSaida | Where-Object { $_ -ne $null })
    for ($i = 0; $i -lt $rotulos.Count; $i++) {
        $val = if ($i -lt $linhasRedis.Count -and -not [string]::IsNullOrWhiteSpace($linhasRedis[$i])) { $linhasRedis[$i] } else { "(nil)" }
        Write-Host ("  {0,-22} = {1}" -f $rotulos[$i], $val)
    }
}

Write-Host ""
Write-Host "=== 3. Contagens PostgreSQL ===" -ForegroundColor Cyan
$pgScript = @'
set -eu
psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -At --field-separator='|' <<'SQL'
SELECT 'ofertas_concluidas_24h' AS metrica, COUNT(*)::TEXT AS valor
FROM ofertas
WHERE status_qualificacao = 'concluido'
  AND analise_concluida_em >= CURRENT_TIMESTAMP - INTERVAL '24 hours'
UNION ALL
SELECT 'concluidas_sem_embedding', COUNT(*)::TEXT
FROM ofertas
WHERE status_qualificacao = 'concluido'
  AND embedding_analise IS NULL
UNION ALL
SELECT 'aprovadas_sem_shopify_gt_15m', COUNT(*)::TEXT
FROM triagem_oferta AS t
JOIN ofertas AS o ON o.id = t.oferta_id
WHERE t.estado = 'estrelada'
  AND t.atualizado_em < CURRENT_TIMESTAMP - INTERVAL '15 minutes'
  AND o.shopify_product_id IS NULL
UNION ALL
SELECT 'falha_ia_definitiva_' || COALESCE(estado, 'null'), COUNT(*)::TEXT
FROM falha_ia_definitiva
GROUP BY estado
ORDER BY metrica;
SQL
'@
$pgSaida = Invoke-ComposeSh -Service "postgres" -Script $pgScript
if ($LASTEXITCODE -ne 0) {
    Write-Host "Falha ao consultar PostgreSQL:" -ForegroundColor Red
    $pgSaida | ForEach-Object { Write-Host $_ }
} else {
    foreach ($linha in $pgSaida) {
        if ([string]::IsNullOrWhiteSpace($linha)) { continue }
        $colunas = $linha -split "\|", 2
        if ($colunas.Length -eq 2) {
            Write-Host ("  {0,-30} = {1}" -f $colunas[0], $colunas[1])
        } else {
            Write-Host ("  {0}" -f $linha)
        }
    }
}
