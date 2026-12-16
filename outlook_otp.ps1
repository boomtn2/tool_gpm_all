# Read Shopee OTP codes for MANY accounts at once from the new Outlook for Windows (olk.exe),
# using the unified inbox of "All accounts" ("Tất cả tài khoản"): its inbox ("Hộp thư đã chọn" / Inbox,
# tabs Focused/Other) and its Junk folder.
# The list item text holds the code ("... Your Shopee OTP Code is: 930657 ..."); the recipient is read from
# the reading pane line "To: <email>" ("Tới: <email>") after selecting the message.
# Input  (env OLK_WANT, JSON): [{"email": "...", "since": <minute of day or -1>, "exclude": ["123456", ...]}, ...]
# Output: "STATUS: ..." lines, one "OTP: <email> <code>" line per account found, then "RESULT: OK|PARTIAL|FAIL ...".
param([int]$TimeoutSec = 120)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @"
using System; using System.Collections.Generic; using System.Runtime.InteropServices; using System.Text;
public static class OtpW32 {
    delegate bool EnumProc(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr p, EnumProc f, IntPtr l);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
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
$RAW = [System.Windows.Automation.TreeWalker]::RawViewWalker
$TRUE_COND = [System.Windows.Automation.Condition]::TrueCondition

function Say([string]$text) { "STATUS: $text"; [Console]::Out.Flush() }

# ---- what to look for
$want = @{}
try { $spec = $env:OLK_WANT | ConvertFrom-Json } catch { "RESULT: FAIL bad OLK_WANT"; exit 2 }
foreach ($w in @($spec)) {
    $want[$w.email.ToLower()] = @{ Since = [int]$w.since; Exclude = @($w.exclude | ForEach-Object { "$_" }) }
}
if (-not $want.Count) { "RESULT: FAIL nothing to look for"; exit 2 }
$found = @{}            # email -> code
$recipientOf = @{}      # list item AutomationId|code -> recipient email(s)

function Get-MainDoc {
    $ids = @((Get-Process olk -ErrorAction SilentlyContinue).Id)
    if (-not $ids) { return $null }
    $wins = $A::RootElement.FindAll($TS::Children, $TRUE_COND) | Where-Object { $ids -contains $_.Current.ProcessId }
    foreach ($w in $wins) {
        foreach ($h in [OtpW32]::Children([IntPtr]$w.Current.NativeWindowHandle, "Chrome_WidgetWin_1")) {
            try {
                $doc = $A::FromHandle($h).FindFirst($TS::Subtree,
                    (New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, $CT::Document)))
                if ($doc -and $doc.FindFirst($TS::Descendants,
                        (New-Object System.Windows.Automation.PropertyCondition($A::AutomationIdProperty, "primaryMailboxRoot_UnifiedInboxSourceId")))) {
                    return $doc
                }
            } catch { }
        }
    }
    $null
}

function All-Of($root, $type) {
    $root.FindAll($TS::Descendants, (New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, $type)))
}

function Select-El($e) {
    $p = $null
    if ($e.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) { $p.Select(); return }
    if ($e.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$p)) { $p.Invoke(); return }
}

function Get-UnifiedFolders($doc) {
    $root = $doc.FindFirst($TS::Descendants,
        (New-Object System.Windows.Automation.PropertyCondition($A::AutomationIdProperty, "primaryMailboxRoot_UnifiedInboxSourceId")))
    if (-not $root) { return @() }
    $p = $null
    if ($root.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$p) -and
        "$($p.Current.ExpandCollapseState)" -ne "Expanded") {
        try { $p.Expand() } catch { }
        Start-Sleep -Milliseconds 800
    }
    $group = $RAW.GetNextSibling($root)
    if (-not $group) { return @() }
    $folders = @(All-Of $group $CT::TreeItem)
    # The first folder of "All accounts" is the unified inbox; its label changes ("Hộp thư", "Hộp thư đã chọn", "Inbox"...).
    $inbox = $folders | Select-Object -First 1
    $junk = $folders | Where-Object { $_.Current.Name -match '^(Email rác|Thư rác|Junk)' } | Select-Object -First 1
    @($inbox, $junk) | Where-Object { $_ }
}

function Minute-Of([string]$name) {
    # "3:01 CH" / "3:01 PM" / "15:01" -> minutes since midnight; a date (older mail) -> -2; none -> -1
    if ($name -match '\b\d{4}-\d{1,2}-\d{1,2}\b|\b\d{1,2}/\d{1,2}(/\d{2,4})?\b') { return -2 }
    $m = [regex]::Match($name, '\b(\d{1,2}):(\d{2})\s*(SA|CH|AM|PM)?\b', 'IgnoreCase')
    if (-not $m.Success) { return -1 }
    $h = [int]$m.Groups[1].Value; $min = [int]$m.Groups[2].Value; $ampm = $m.Groups[3].Value.ToUpper()
    if ($ampm -in @("CH", "PM") -and $h -lt 12) { $h += 12 }
    if ($ampm -in @("SA", "AM") -and $h -eq 12) { $h = 0 }
    $h * 60 + $min
}

function Pending { @($want.Keys | Where-Object { -not $found.ContainsKey($_) }) }

# Lowest "since" among accounts still waiting: older mails cannot match anyone.
function Oldest-Wanted {
    $min = 99999
    foreach ($e in Pending) { $s = $want[$e].Since; if ($s -lt 0) { return -1 }; if ($s -lt $min) { $min = $s } }
    $min
}

function Read-Recipient($doc, [string]$code) {
    # Wait until the reading pane shows this message (its body has the code), then read the "To" line.
    $until = (Get-Date).AddSeconds(5)
    do {
        $to = $doc.FindAll($TS::Descendants, $TRUE_COND) | Where-Object {
            $_.Current.AutomationId -match '_TO$' } | Select-Object -First 1
        if ($to) {
            $pane = $doc.FindFirst($TS::Descendants, (New-Object System.Windows.Automation.PropertyCondition($A::NameProperty, $code)))
            if ($pane) {
                return @([regex]::Matches($to.Current.Name, '[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]+') |
                    ForEach-Object { $_.Value.ToLower() })
            }
        }
        Start-Sleep -Milliseconds 300
    } while ((Get-Date) -lt $until)
    @()
}

function Scan-Items($doc, $items, $oldest) {
    foreach ($item in $items) {
        if (-not (Pending)) { return }
        try { $name = $item.Current.Name -replace '\s+', ' '; $id = $item.Current.AutomationId } catch { continue }
        $m = [regex]::Match($name, '(?i)shopee.*OTP(?: Code)?(?: is)?\s*:?\s*(\d{6})\b')
        if (-not $m.Success) { continue }
        $code = $m.Groups[1].Value
        $minute = Minute-Of $name
        if ($minute -eq -2) { continue }                                     # not today
        if ($oldest -ge 0 -and $minute -ge 0 -and $minute -lt $oldest) { continue }
        $key = $id + "|" + $code
        if (-not $recipientOf.ContainsKey($key)) {
            Select-El $item
            $recipientOf[$key] = @(Read-Recipient $doc $code)
            if ($env:OLK_DEBUG) { "SEEN: $code minute=$minute -> " + ($recipientOf[$key] -join ","); [Console]::Out.Flush() }
        }
        foreach ($r in $recipientOf[$key]) {
            if (-not $want.ContainsKey($r) -or $found.ContainsKey($r)) { continue }
            $w = $want[$r]
            if ($w.Exclude -contains $code) { continue }
            if ($w.Since -ge 0 -and $minute -ge 0 -and $minute -lt $w.Since) { continue }
            $found[$r] = $code                                               # list is newest first
            "OTP: $r $code"; [Console]::Out.Flush()
        }
    }
}

# The message list only renders the top messages: scroll down until mails are older than anything still wanted.
function Scan-List($doc) {
    $oldest = Oldest-Wanted
    $lastId = ""
    for ($page = 0; $page -lt 25 -and (Pending); $page++) {
        $items = @(All-Of $doc $CT::ListItem)
        if ($env:OLK_DEBUG) { "LIST: page $page, " + $items.Count + " items" }
        if (-not $items) { return }
        Scan-Items $doc $items $oldest
        $last = $items[$items.Count - 1]
        try { $lastName = $last.Current.Name; $id = $last.Current.AutomationId } catch { return }
        $lastMinute = Minute-Of $lastName
        if ($lastMinute -eq -2) { return }                                   # reached mails from earlier days
        if ($oldest -ge 0 -and $lastMinute -ge 0 -and $lastMinute -lt $oldest) { return }
        if ($id -eq $lastId) { return }                                      # end of the list
        $lastId = $id
        $p = $null
        if ($last.TryGetCurrentPattern([System.Windows.Automation.ScrollItemPattern]::Pattern, [ref]$p)) {
            try { $p.ScrollIntoView() } catch { return }
        } else { return }
        Start-Sleep -Milliseconds 900
    }
}

$doc = Get-MainDoc
$ready = (Get-Date).AddSeconds(40)
while (-not $doc -and (Get-Date) -lt $ready -and (Get-Process olk -ErrorAction SilentlyContinue)) {
    Start-Sleep 2; $doc = Get-MainDoc                  # Outlook just started: folder pane still loading
}
if (-not $doc) { "RESULT: FAIL Outlook is not open (open the new Outlook app first)"; exit 1 }
$deadline = (Get-Date).AddSeconds($TimeoutSec)
$round = 0
while ((Get-Date) -lt $deadline -and (Pending)) {
    $round++
    $doc = Get-MainDoc
    if (-not $doc) { break }
    foreach ($folder in (Get-UnifiedFolders $doc)) {
        if (-not (Pending)) { break }
        Select-El $folder
        Start-Sleep -Milliseconds 1500
        $tabs = @(All-Of $doc $CT::TabItem | Where-Object { $_.Current.Name -match '^(Focused|Other|Ưu tiên|Khác)$' })
        if (-not $tabs) { $tabs = @($null) }
        foreach ($tab in $tabs) {
            if (-not (Pending)) { break }
            if ($tab) { Select-El $tab; Start-Sleep -Milliseconds 1200 }
            Scan-List $doc
        }
    }
    if ((Pending) -and $round -eq 1) { Say ("Waiting for Shopee OTP mail: " + ((Pending) -join ", ")) }
    if (Pending) { Start-Sleep 4 }
}
if (-not (Pending)) { "RESULT: OK"; exit 0 }
if ($found.Count) { "RESULT: PARTIAL missing " + ((Pending) -join ","); exit 0 }
"RESULT: FAIL no new Shopee OTP mail in $TimeoutSec s"
exit 1
