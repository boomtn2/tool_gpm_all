# Add a Microsoft account (hotmail/outlook.com) to the new Outlook for Windows (olk.exe) automatically:
#   Settings > Accounts > Add account -> email -> Continue -> wait "Adding account..." ->
#   Microsoft sign-in window: "Use your password instead" if asked -> password -> Sign in -> Done.
# Outlook's own pages are read with UI Automation. The Microsoft sign-in window (WWAHost) cannot be read,
# so it is screenshotted and read with the built-in Windows OCR, then clicked / typed into.
# The password comes from the OLK_PASSWORD environment variable (not the command line).
# Output: lines "STATUS: ..." while working, last line "RESULT: OK ..." or "RESULT: FAIL ...". Exit code 0 = OK.
param(
    [Parameter(Mandatory = $true)][string]$Email,
    [int]$TimeoutSec = 180
)
$ErrorActionPreference = "Stop"
$Password = $env:OLK_PASSWORD
if (-not $Password) { "RESULT: FAIL missing password (OLK_PASSWORD)"; exit 2 }

Add-Type -AssemblyName System.Drawing, System.Windows.Forms, UIAutomationClient, UIAutomationTypes, System.Runtime.WindowsRuntime
Add-Type @"
using System; using System.Collections.Generic; using System.Runtime.InteropServices; using System.Text;
public static class OlkW32 {
    delegate bool EnumProc(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr p, EnumProc f, IntPtr l);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint f);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint f, int x, int y, uint d, IntPtr e);
    public struct RECT { public int L, T, R, B; }
    public static List<IntPtr> Children(IntPtr parent, string cls) {
        var list = new List<IntPtr>();
        EnumChildWindows(parent, (h, l) => { var sb = new StringBuilder(256); GetClassName(h, sb, 256);
            if (sb.ToString() == cls) list.Add(h); return true; }, IntPtr.Zero);
        return list;
    }
}
"@
$A = [System.Windows.Automation.AutomationElement]
$TS = [System.Windows.Automation.TreeScope]
$CT = [System.Windows.Automation.ControlType]
$TRUE_COND = [System.Windows.Automation.Condition]::TrueCondition

function Say([string]$text) { "STATUS: $text"; [Console]::Out.Flush() }
function Fail([string]$text) { "RESULT: FAIL $text"; exit 1 }

# ------------------------------------------------------------------ Outlook (UI Automation)
function Get-OlkWindows {
    $ids = @((Get-Process olk -ErrorAction SilentlyContinue).Id)
    if (-not $ids) { return @() }
    @($A::RootElement.FindAll($TS::Children, $TRUE_COND) | Where-Object { $ids -contains $_.Current.ProcessId })
}

# Each Outlook window hosts a WebView2 (Chrome_WidgetWin_1); its Document holds the page.
function Get-OlkDocs {
    foreach ($w in Get-OlkWindows) {
        foreach ($h in [OlkW32]::Children([IntPtr]$w.Current.NativeWindowHandle, "Chrome_WidgetWin_1")) {
            try {
                $doc = $A::FromHandle($h).FindFirst($TS::Subtree,
                    (New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, $CT::Document)))
                if ($doc) { $doc }
            } catch { }
        }
    }
}

function Find-Olk([string]$name, $type = $null, [string]$id = "") {
    foreach ($doc in Get-OlkDocs) {
        try { $all = $doc.FindAll($TS::Descendants, $TRUE_COND) } catch { continue }
        foreach ($e in $all) {
            try {
                $c = $e.Current
                if ($c.IsOffscreen) { continue }
                if ($id -and $c.AutomationId -ne $id) { continue }
                if ($name -and $c.Name -notmatch $name) { continue }
                if ($type -and $c.ControlType -ne $type) { continue }
                return $e
            } catch { }
        }
    }
    $null
}

function Wait-Olk([string]$name, $type = $null, [int]$sec = 20, [string]$id = "") {
    $deadline = (Get-Date).AddSeconds($sec)
    do {
        $e = Find-Olk $name $type $id
        if ($e) { return $e }
        Start-Sleep -Milliseconds 700
    } while ((Get-Date) -lt $deadline)
    $null
}

function Invoke-El($e) {
    $p = $null
    if ($e.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$p)) { $p.Invoke(); return }
    if ($e.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) { $p.Select(); return }
    throw "cannot click '$($e.Current.Name)'"
}

function Start-Outlook {
    if (Get-OlkDocs) { return }
    Say "Opening Outlook"
    Start-Process "shell:AppsFolder\Microsoft.OutlookForWindows_8wekyb3d8bbwe!Microsoft.OutlookforWindows"
    $deadline = (Get-Date).AddSeconds(60)
    while (-not (Find-Olk '^Settings$' $CT::Button)) {
        if ((Get-Date) -gt $deadline) { Fail "Outlook did not open" }
        Start-Sleep 1
    }
}

function Open-AddAccount {
    # Already on the dialog (email box), or on a previous "Success!" screen.
    if (Find-Olk "" $null "suggestedAccountsComboBox") { return }
    $again = Find-Olk '^Add another account$' $CT::Button
    if ($again) { Invoke-El $again; return }
    $add = Find-Olk '^Add account$' $CT::Button
    if (-not $add) {
        Say "Opening Settings > Accounts"
        $settings = Wait-Olk '^Settings$' $CT::Button 30
        if (-not $settings) { Fail "Settings button not found in Outlook" }
        Invoke-El $settings
        $add = Wait-Olk '^Add account$' $CT::Button 8
        if (-not $add) {
            foreach ($tab in '^Accounts$', '^Your accounts$') {
                $t = Wait-Olk $tab $null 8
                if ($t) { Invoke-El $t; Start-Sleep 1 }
            }
            $add = Wait-Olk '^Add account$' $CT::Button 15
        }
        if (-not $add) { Fail "Add account button not found" }
    }
    Invoke-El $add
}

# ------------------------------------------------------------------ Microsoft sign-in window (OCR)
function Get-SignIn {
    $frames = $A::RootElement.FindAll($TS::Children,
        (New-Object System.Windows.Automation.PropertyCondition($A::ClassNameProperty, "ApplicationFrameWindow")))
    foreach ($f in $frames) {
        try {
            $inner = $f.FindFirst($TS::Children, (New-Object System.Windows.Automation.PropertyCondition($A::NameProperty, "Microsoft account")))
            if ($inner -and -not $f.Current.BoundingRectangle.IsEmpty) { return $f }
        } catch { }
    }
    $null
}

$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$AsTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } |
    Select-Object -First 1
function Await($op, [Type]$t) { $task = $AsTask.MakeGenericMethod($t).Invoke($null, @($op)); [void]$task.Wait(-1); $task.Result }
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
$Ocr = $null
try { $Ocr = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new("en-US")) } catch { }
if (-not $Ocr) { $Ocr = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
if (-not $Ocr) { "RESULT: FAIL Windows OCR is not available"; exit 1 }
$Shot = Join-Path $env:TEMP ("olk_signin_{0}.png" -f $PID)
$Scale = 2

# Returns the text lines of the sign-in window: @{Text; X; Y; W; H} in window pixels.
function Read-SignIn($f) {
    $h = [IntPtr]$f.Current.NativeWindowHandle
    $r = New-Object OlkW32+RECT; [void][OlkW32]::GetWindowRect($h, [ref]$r)
    $w = $r.R - $r.L; $hh = $r.B - $r.T
    if ($w -le 0 -or $hh -le 0) { return @() }
    $bmp = New-Object System.Drawing.Bitmap($w, $hh); $g = [System.Drawing.Graphics]::FromImage($bmp)
    $hdc = $g.GetHdc(); [void][OlkW32]::PrintWindow($h, $hdc, 2); $g.ReleaseHdc($hdc); $g.Dispose()
    $big = New-Object System.Drawing.Bitmap($bmp, ($w * $Scale), ($hh * $Scale)); $bmp.Dispose()
    $big.Save($Shot, [System.Drawing.Imaging.ImageFormat]::Png); $big.Dispose()
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Shot)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $sb = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $res = Await ($Ocr.RecognizeAsync($sb)) ([Windows.Media.Ocr.OcrResult])
    $stream.Dispose()
    foreach ($line in $res.Lines) {
        $x1 = 1e9; $y1 = 1e9; $x2 = 0; $y2 = 0
        foreach ($wd in $line.Words) {
            $b = $wd.BoundingRect
            $x1 = [Math]::Min($x1, $b.X); $y1 = [Math]::Min($y1, $b.Y)
            $x2 = [Math]::Max($x2, $b.X + $b.Width); $y2 = [Math]::Max($y2, $b.Y + $b.Height)
        }
        [pscustomobject]@{ Text = $line.Text; X = $x1 / $Scale; Y = $y1 / $Scale; W = ($x2 - $x1) / $Scale; H = ($y2 - $y1) / $Scale }
    }
}

function Find-Line($lines, [string]$pattern) { $lines | Where-Object { $_.Text -match $pattern } | Select-Object -First 1 }

function Focus-SignIn($f) {
    $h = [IntPtr]$f.Current.NativeWindowHandle
    [void][OlkW32]::SetForegroundWindow($h); Start-Sleep -Milliseconds 300
    if ([OlkW32]::GetForegroundWindow() -ne $h) {
        # Windows may refuse focus stealing; a harmless Alt tap usually unlocks it.
        [System.Windows.Forms.SendKeys]::SendWait("%"); [void][OlkW32]::SetForegroundWindow($h); Start-Sleep -Milliseconds 300
    }
    if ([OlkW32]::GetForegroundWindow() -ne $h) { throw "sign-in window could not be brought to front" }
}

function Click-SignIn($f, [double]$x, [double]$y) {
    Focus-SignIn $f
    $r = New-Object OlkW32+RECT; [void][OlkW32]::GetWindowRect([IntPtr]$f.Current.NativeWindowHandle, [ref]$r)
    [void][OlkW32]::SetCursorPos([int]($r.L + $x), [int]($r.T + $y)); Start-Sleep -Milliseconds 120
    [OlkW32]::mouse_event(2, 0, 0, 0, [IntPtr]::Zero); [OlkW32]::mouse_event(4, 0, 0, 0, [IntPtr]::Zero)
}

function Type-SignIn($f, [string]$keys) {
    Focus-SignIn $f
    [System.Windows.Forms.SendKeys]::SendWait($keys)
}

function Escape-Keys([string]$s) { [regex]::Replace($s, '[+^%~(){}\[\]]', { param($m) "{" + $m.Value + "}" }) }

function Click-Line($f, $line) { Click-SignIn $f ($line.X + [Math]::Min($line.W, 120) / 2) ($line.Y + $line.H / 2) }

# ------------------------------------------------------------------ main flow
Start-Outlook
Open-AddAccount
$box = Wait-Olk "" $null 20 "suggestedAccountsComboBox"
if (-not $box) { Fail "email box not found in Add account dialog" }
$vp = $null
[void]$box.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)
$box.SetFocus(); $vp.SetValue($Email); Start-Sleep -Milliseconds 500
$continue = Wait-Olk '^Continue$' $CT::Button 10
if (-not $continue) { Fail "Continue button not found" }
$until = (Get-Date).AddSeconds(8)
while (-not $continue.Current.IsEnabled -and (Get-Date) -lt $until) {
    $already = Find-Olk "(?i)already (been )?added"
    if ($already) { Fail ("Outlook: " + $already.Current.Name) }
    Start-Sleep -Milliseconds 500
}
if (-not $continue.Current.IsEnabled) {
    $already = Find-Olk "(?i)already (been )?added"
    if ($already) { Fail ("Outlook: " + $already.Current.Name) }
    Fail "Continue button stays disabled (email not accepted)"
}
Invoke-El $continue
Say "Continue clicked, adding account"

$deadline = (Get-Date).AddSeconds($TimeoutSec)
$passwordTries = 0
$sawSignIn = $false
$lastPage = ""
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 1500
    if (Find-Olk '^Success!$') {
        $done = Find-Olk '^Done$' $CT::Button
        if ($done) { Invoke-El $done }
        "RESULT: OK $Email"
        exit 0
    }
    $already = Find-Olk "(?i)already (been )?added|already exists|already in Outlook"
    if ($already) { Fail ("Outlook: " + $already.Current.Name) }
    $f = Get-SignIn
    if (-not $f) {
        if ($sawSignIn -and (Find-Olk "didn't sign in|try to add your email account again|couldn't|went wrong")) {
            Fail "Outlook says the sign-in did not finish"
        }
        continue
    }
    $sawSignIn = $true
    $lines = @(Read-SignIn $f)
    $all = ($lines | ForEach-Object { $_.Text }) -join " | "
    if ($all -match "(?i)incorrect|doesn't exist|does not exist|isn't valid|locked|been blocked|suspended") { Fail "Microsoft: $all" }

    if ($all -match "(?i)Enter password") {
        if ($lastPage -ne "password") { Say "Entering password" }
        $lastPage = "password"
        if ($passwordTries -ge 2) { continue }      # already typed: wait for the next page
        $passwordTries++
        $field = Find-Line $lines '(?i)^p?assword$'
        $title = Find-Line $lines '(?i)Enter password'
        if ($field) { Click-SignIn $f ($field.X + 80) ($field.Y + $field.H / 2) }
        elseif ($title) { Click-SignIn $f ($title.X + 80) ($title.Y + 50) }
        Type-SignIn $f "^a"; Start-Sleep -Milliseconds 200
        Type-SignIn $f (Escape-Keys $Password); Start-Sleep -Milliseconds 300
        Type-SignIn $f "{ENTER}"
        Start-Sleep 3
        continue
    }
    $instead = Find-Line $lines '(?i)ass\w*\s*inste|password instead'
    if ($instead) {
        if ($lastPage -ne "verify") { Say "Verify email page: choosing 'Use your password instead'" }
        $lastPage = "verify"
        Click-Line $f $instead
        Start-Sleep 3
        continue
    }
    if ($all -match "(?i)Stay signed in") {
        Say "Stay signed in: Yes"; $lastPage = "stay"
        $yes = Find-Line $lines '^Yes$'
        if ($yes) { Click-Line $f $yes } else { Type-SignIn $f "{ENTER}" }
        Start-Sleep 3
        continue
    }
    if ($all -match "(?i)protect your account|verify your identity|Enter code|prove you|puzzle|security info|unusual activity|Approve sign in") {
        if ($lastPage -ne "user") { Say "NEED USER: $all" }
        $lastPage = "user"
        continue
    }
}
Fail "timed out after $TimeoutSec s"
