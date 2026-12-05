#requires -Version 5.1
<#
.SYNOPSIS
  proxy-dl.ps1 - reliable downloader for unreliable networks (PowerShell edition).
  Pure PowerShell 5.1+, no external dependencies.

.EXAMPLES
  .\proxydl.ps1 -Url 'https://example.com/big.iso' -Output 'big.iso'
  .\proxydl.ps1 -Url 'https://example.com/big.iso' -Output 'big.iso' -Workers 8 -Proxy 'http://127.0.0.1:8080'
  .\proxydl.ps1 -Url 'https://example.com/big.iso' -Output 'big.iso' -Verify -Repair
  .\proxydl.ps1 -Url 'https://example.com/big.iso' -Info
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory=$true,Position=0)][string]$Url,
  [Parameter(Position=1)][string]$Output,
  [string]$Proxy,
  [ValidateRange(1,64)][int]$Workers = 6,
  [string]$Chunk = '8m',
  [string]$Sha256,
  [switch]$Verify,
  [switch]$Repair,
  [switch]$Info,
  [switch]$NoResume,
  [switch]$NoParallel,
  [switch]$Insecure,
  [int]$Timeout = 60,
  [int]$Retries = 5,
  [string]$Header
)

$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Parse-Size([string]$s) {
  $s = $s.Trim().ToLower()
  if ($s -match '^([0-9.]+)\s*([bkmgt])$') {
    $n = [double]$Matches[1]
    switch ($Matches[2]) {
      'b' { return [int]$n }
      'k' { return [int]($n*1KB) }
      'm' { return [int]($n*1MB) }
      'g' { return [int]($n*1GB) }
      't' { return [int64]($n*1TB) }
    }
  }
  return [int64]$s
}
function Human([double]$n) {
  foreach ($u in @('B','K','M','G','T')) {
    if ([Math]::Abs($n) -lt 1024) {
      if ($u -eq 'B') { return ('{0}B' -f [int]$n) }
      return ('{0:N1}{1}' -f $n,$u)
    }
    $n = $n/1024
  }
  return ('{0:N1}P' -f $n)
}
function Build-Headers {
  $h = @{}
  $h['User-Agent'] = 'proxy-dl-ps/1.0'
  if ($Header) {
    foreach ($line in ($Header -split "`n")) {
      if ($line -match '^\s*([\w-]+)\s*:\s*(.*)$') { $h[$Matches[1]] = $Matches[2] }
    }
  }
  return $h
}
function Make-Request([string]$targetUrl,[hashtable]$hdr,[string]$method) {
  $req = [System.Net.HttpWebRequest]::Create($targetUrl)
  $req.Method = $method
  $req.Timeout = $Timeout*1000
  $req.ReadWriteTimeout = $Timeout*1000
  $req.UserAgent = $hdr['User-Agent']
  if ($Proxy) { $req.Proxy = [System.Net.WebProxy]::new($Proxy) }
  if ($Insecure) { $req.ServerCertificateValidationCallback = { $true } }
  foreach ($k in $hdr.Keys) {
    if ($k -eq 'User-Agent') { continue }
    try { $req.Headers[$k] = $hdr[$k] } catch { }
  }
  return $req
}

# ---------- probe (INLINE - avoids function return-value pitfalls) ----------
Write-Host "Probing $Url ..."
$remoteSize = [int64]0
$remoteRanges = $false
$remoteEtag = ''
$remoteFinal = $Url
try {
  $hh = Build-Headers
  $rq = Make-Request $Url $hh 'HEAD'
  $rp = $rq.GetResponse()
  $remoteSize = [int64]$rp.ContentLength
  $remoteRanges = ($rp.Headers['Accept-Ranges'] -eq 'bytes')
  $remoteEtag = [string]$rp.Headers['ETag']
  $remoteFinal = $rp.ResponseUri.AbsoluteUri
  $rp.Close()
} catch { $remoteRanges = $false }
if (-not $remoteRanges -or $remoteSize -le 0) {
  try {
    $hh2 = Build-Headers
    $hh2['Range'] = 'bytes=0-0'
    $rq2 = Make-Request $Url $hh2 'GET'
    $rp2 = $rq2.GetResponse()
    $cr = [string]$rp2.Headers['Content-Range']
    if ($cr -match '/(\d+)$') { $remoteSize = [int64]$Matches[1] }
    if ([int]$rp2.StatusCode -eq 206) { $remoteRanges = $true }
    $remoteFinal = $rp2.ResponseUri.AbsoluteUri
    $rp2.Close()
  } catch { }
}
$sz = Human $remoteSize
Write-Host ("  size: {0} | ranges: {1}" -f $sz,$remoteRanges)

if ($Info) {
  Write-Host "URL:           $remoteFinal"
  Write-Host "Size:          $sz"
  Write-Host "Range support: $remoteRanges"
  Write-Host "ETag:          $remoteEtag"
  exit 0
}
if ($remoteSize -le 0) { throw 'Could not determine file size' }

# ---------- state ----------
function State-Path([string]$f) { return ($f + '.proxydl.json') }
function Load-State([string]$f) {
  $p = State-Path $f
  if (Test-Path $p) { try { return (Get-Content $p -Raw | ConvertFrom-Json) } catch { return $null } }
  return $null
}
function Save-State([string]$f,$o) {
  $p = State-Path $f
  $o | ConvertTo-Json -Compress -Depth 5 | Set-Content ($p+'.tmp') -Encoding UTF8
  Move-Item ($p+'.tmp') $p -Force
}
function Clear-State([string]$f) { $p=State-Path $f; if(Test-Path $p){Remove-Item $p -Force -ErrorAction SilentlyContinue} }

# ---------- verify / repair ----------
if ($Verify) {
  if (-not (Test-Path $Output)) { throw "Local file not found: $Output" }
  $localSize = (Get-Item $Output).Length
  if (-not $remoteRanges) { throw 'Server does not support Range' }
  if ($localSize -ne $remoteSize -and -not $Repair) {
    throw ("Size mismatch: local {0}, remote {1}. Use -Repair." -f (Human $localSize),(Human $remoteSize))
  }
  $seg = Parse-Size $Chunk
  $rs = @()
  for ($s=0; $s -lt $remoteSize; $s+=$seg) { $rs += ,@($s,[Math]::Min($s+$seg-1,$remoteSize-1)) }
  Write-Host ("Checking {0} segment(s) with {1} worker(s)" -f $rs.Count,$Workers)

  $hdrTxt = $Header -join "`n"

  $vb = {
    param($u,$file,$myRanges,$doRepair,$hTxt,$to,$prx,$ins)
    $badBag = New-Object System.Collections.ArrayList
    $repBag = New-Object System.Collections.ArrayList
    $errBag = New-Object System.Collections.ArrayList
    foreach ($r in $myRanges) {
      try {
        $h=@{}; foreach($l in ($hTxt -split "`n")){ if($l -match '^\s*([\w-]+)\s*:\s*(.*)$'){$h[$Matches[1]]=$Matches[2]} }
        $h['User-Agent']='proxy-dl-ps/1.0'
        $q=[System.Net.HttpWebRequest]::Create($u); $q.Method='GET'; $q.Timeout=$to*1000; $q.ReadWriteTimeout=$to*1000
        $q.UserAgent=$h['User-Agent']
        if($prx){$q.Proxy=[System.Net.WebProxy]::new($prx)}
        if($ins){$q.ServerCertificateValidationCallback={$true}}
        foreach($k in $h.Keys){if($k -ne 'User-Agent'){try{$q.Headers[$k]=$h[$k]}catch{}}}
        $q.AddRange([int64]$r[0],[int64]$r[1])
        $resp=$q.GetResponse()
        if([int]$resp.StatusCode -ne 206){$code=[int]$resp.StatusCode;$rng=$h['Range'];$resp.Close();throw "no Range: HTTP $code range=$rng"}
        $st=$resp.GetResponseStream()
        $fs=[System.IO.File]::Open($file,'Open','ReadWrite','ReadWrite')
        try {
          $buf=New-Object byte[] (262144); $pos=[int64]$r[0]
          while($pos -le [int64]$r[1]){
            $want=[int][Math]::Min($buf.Length,([int64]$r[1]-$pos+1))
            $read=$st.Read($buf,0,$want); if($read -le 0){break}
            $fs.Seek($pos,[System.IO.SeekOrigin]::Begin)|Out-Null
            $loc=New-Object byte[] $read; $got=$fs.Read($loc,0,$read)
            $sl=New-Object byte[] $read; [Array]::Copy($buf,0,$sl,0,$read)
            $same=($got -eq $read)
            if($same){for($i=0;$i -lt $read;$i++){if($loc[$i] -ne $sl[$i]){$same=$false;break}}}
            if(-not $same){
              if($doRepair){$fs.Seek($pos,[System.IO.SeekOrigin]::Begin)|Out-Null;$fs.Write($sl,0,$read);[void]$repBag.Add("block @ $pos")}
              else{[void]$badBag.Add("block @ $pos")}
            }
            $pos+=$read
          }
        } finally {$fs.Close();$st.Close();$resp.Close()}
      } catch {[void]$errBag.Add("segment @ $($r[0]): $_")}
    }
    return [pscustomobject]@{Bad=$badBag;Rep=$repBag;Err=$errBag}
  }
  $jobs=@()
  for($i=0;$i -lt $Workers;$i++){
    $bucket=@(); for($j=$i;$j -lt $rs.Count;$j+=$Workers){$bucket+=,$rs[$j]}
    if($bucket.Count){$jobs+=Start-Job -ScriptBlock $vb -ArgumentList @($remoteFinal,(Resolve-Path $Output).Path,$bucket,[bool]$Repair,$hdrTxt,$Timeout,$Proxy,[bool]$Insecure)}
  }
  $bad=New-Object System.Collections.ArrayList
  $rep=New-Object System.Collections.ArrayList
  $err=New-Object System.Collections.ArrayList
  foreach($j in $jobs){
    $res=Wait-Job $j | Receive-Job
    if($res){foreach($x in $res.Bad){[void]$bad.Add($x)};foreach($x in $res.Rep){[void]$rep.Add($x)};foreach($x in $res.Err){[void]$err.Add($x)}}
    $j|Remove-Job -Force
  }
  if($err.Count){Write-Warning "$($err.Count) segment(s) failed"; $err|Select-Object -First 5|%{Write-Host "  - $_"}}
  if($rep.Count){Write-Host "REPAIRED: $($rep.Count) block(s)" -ForegroundColor Green}
  if($bad.Count){Write-Host "FAILED: $($bad.Count) block(s) differ (use -Repair)" -ForegroundColor Red; exit 1}
  if($Repair -and (Get-Item $Output).Length -gt $remoteSize){
    $fs=[System.IO.File]::Open($Output,'Open','Write','None'); try{$fs.SetLength($remoteSize)}finally{$fs.Close()}
  }
  Write-Host "OK" -ForegroundColor Green; exit 0
}

# ---------- download ----------
if (-not $Output) {
  $dlDir = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) 'downloads'
  if(-not (Test-Path $dlDir)){New-Item -ItemType Directory -Path $dlDir -Force|Out-Null}
  $name = [IO.Path]::GetFileName(([uri]$Url).AbsolutePath); if(-not $name){$name='download.bin'}
  $Output = Join-Path $dlDir $name
}
$dir = Split-Path $Output -Parent
if($dir -and -not (Test-Path $dir)){New-Item -ItemType Directory -Path $dir -Force|Out-Null}

$chunkBytes = Parse-Size $Chunk
$segments = @()
for($s=0;$s -lt $remoteSize;$s+=$chunkBytes){$segments+=,@($s,[Math]::Min($s+$chunkBytes-1,$remoteSize-1))}
$parallel = $remoteRanges -and -not $NoParallel -and $segments.Count -gt 1
if($parallel){Write-Host ("  mode: {0} segment(s) x {1} | {2} worker(s)" -f $segments.Count,(Human $chunkBytes),$Workers)}
else{Write-Host '  mode: single stream'}

$state=$null
if(-not $NoResume){$state=Load-State $Output}
if($state -and ($state.size -ne $remoteSize -or $state.url -ne $Url -or $state.chunk -ne $chunkBytes)){
  Write-Host '  state mismatch; starting fresh'; $state=$null
}
$done=@(); if($state){$done=@($state.done|Where-Object{$_ -ge 0 -and $_ -lt $segments.Count})}
$hdrTxt=$Header -join "`n"

if($parallel){
  $fs=[System.IO.File]::Open($Output,'OpenOrCreate','ReadWrite','ReadWrite'); $fs.SetLength($remoteSize); $fs.Close()
  $db={
    param($u,$file,$idx,$range,$hTxt,$to,$prx,$ins)
    $h=@{}; foreach($l in ($hTxt -split "`n")){if($l -match '^\s*([\w-]+)\s*:\s*(.*)$'){$h[$Matches[1]]=$Matches[2]}}
    $h['User-Agent']='proxy-dl-ps/1.0'
    $att=0
    while($true){
      try{
        $q=[System.Net.HttpWebRequest]::Create($u); $q.Method='GET'; $q.Timeout=$to*1000; $q.ReadWriteTimeout=$to*1000
        $q.UserAgent=$h['User-Agent']
        if($prx){$q.Proxy=[System.Net.WebProxy]::new($prx)}
        if($ins){$q.ServerCertificateValidationCallback={$true}}
        foreach($k in $h.Keys){if($k -ne 'User-Agent'){try{$q.Headers[$k]=$h[$k]}catch{}}}
        $q.AddRange([int64]$range[0],[int64]$range[1])
        $resp=$q.GetResponse(); if([int]$resp.StatusCode -ne 206){$code=[int]$resp.StatusCode;$resp.Close();throw "no Range: HTTP $code"}
        $st=$resp.GetResponseStream(); $fs2=[System.IO.File]::Open($file,'Open','ReadWrite','ReadWrite')
        try{
          $buf=New-Object byte[] (262144); $pos=[int64]$range[0]
          while($pos -le [int64]$range[1]){
            $want=[int][Math]::Min($buf.Length,([int64]$range[1]-$pos+1))
            $read=$st.Read($buf,0,$want); if($read -le 0){throw 'early close'}
            $fs2.Seek($pos,[System.IO.SeekOrigin]::Begin)|Out-Null; $fs2.Write($buf,0,$read); $pos+=$read
          }
        } finally {$fs2.Close();$st.Close();$resp.Close()}
        return $idx
      }catch{
        $att++; if($att -gt 5){throw}
        Start-Sleep -Seconds ([Math]::Min([Math]::Pow(2,$att-1),8))
      }
    }
  }
  $todos=@(); for($i=0;$i -lt $segments.Count;$i++){if($done -notcontains $i){$todos+=$i}}
  $running=@(); $next=0; $completed=@($done)
  while($next -lt $todos.Count -or $running.Count -gt 0){
    while($running.Count -lt $Workers -and $next -lt $todos.Count){
      $i=$todos[$next];$next++
      $running+=Start-Job -ScriptBlock $db -ArgumentList @($remoteFinal,(Resolve-Path $Output).Path,$i,$segments[$i],$hdrTxt,$Timeout,$Proxy,[bool]$Insecure)
    }
    $f=$running|Wait-Job -Any -Timeout 5
    if($f){
      $idx=$f|Receive-Job; if($null -ne $idx){$completed+=[int]$idx}
      $running=@($running|Where-Object{$_.Id -ne $f.Id}); $f|Remove-Job -Force
      $pct=[Math]::Round(100.0*$completed.Count/$segments.Count,1)
      Write-Progress -Activity 'proxy-dl' -Status "$($completed.Count)/$($segments.Count)" -PercentComplete $pct
      $st=[pscustomobject]@{version=1;url=$Url;size=$remoteSize;chunk=$chunkBytes;done=@($completed|Sort-Object)}
      Save-State $Output $st
    }
  }
  Write-Progress -Activity 'proxy-dl' -Completed
} else {
  $h=Build-Headers; $existing=0
  if((Test-Path $Output) -and -not $NoResume){$existing=(Get-Item $Output).Length; if($existing -gt 0){$h['Range']="bytes=$existing-"}}
  $q=Make-Request $remoteFinal $h 'GET'; $resp=$q.GetResponse()
  $mode=if($existing -gt 0){'Append'}else{'Create'}
  $fs=[System.IO.File]::Open($Output,$mode,'Write','None'); $st=$resp.GetResponseStream()
  $buf=New-Object byte[] (262144)
  while(($read=$st.Read($buf,0,$buf.Length)) -gt 0){$fs.Write($buf,0,$read)}
  $fs.Close();$st.Close();$resp.Close()
}

$finalSize=(Get-Item $Output).Length
if($finalSize -ne $remoteSize){
  throw ("Incomplete download: got {0} of {1}. Re-run to resume." -f (Human $finalSize),(Human $remoteSize))
}
if($Sha256){
  $actual=(Get-FileHash -Algorithm SHA256 -Path $Output).Hash
  if($actual.ToLower() -ne $Sha256.ToLower()){throw "SHA-256 mismatch: got $actual"}
  Write-Host '  SHA-256 OK' -ForegroundColor Green
}
Clear-State $Output
Write-Host ("done: {0} ({1})" -f $Output,(Human $finalSize)) -ForegroundColor Green
