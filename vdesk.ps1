# Windows 10 (build 19041+) virtual desktop helper, via the shell's internal COM interfaces.
#   vdesk.ps1 list
#   vdesk.ps1 ensure -Name Hotmail            -> creates the desktop if missing, prints its GUID
#   vdesk.ps1 switch -Name Hotmail            (use -Name "" or main to go to the first desktop)
#   vdesk.ps1 move   -Name Hotmail -Hwnds 123,456
#   vdesk.ps1 movepid -Name Hotmail -Pids 111,222   (all visible top-level windows of those processes)
#   vdesk.ps1 remove -Name Hotmail            (windows on it move to the first desktop)
param(
    [Parameter(Position = 0)][string]$Action = "list",
    [string]$Name = "",
    [string]$Hwnds = "",
    [string]$Pids = ""
)
$ErrorActionPreference = "Stop"

Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

namespace VDesk {
  [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("6D5140C1-7436-11CE-8034-00AA006009FA")]
  interface IServiceProvider10 {
    [return: MarshalAs(UnmanagedType.IUnknown)] object QueryService(ref Guid service, ref Guid riid);
  }
  [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("92CA9DCD-5622-4BBA-A805-5E9F541BD8C9")]
  interface IObjectArray {
    void GetCount(out int count);
    void GetAt(int index, ref Guid iid, [MarshalAs(UnmanagedType.Interface)] out object obj);
  }
  [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("FF72FFDD-BE7E-43FC-9C03-AD81681E88E4")]
  interface IVirtualDesktop {
    bool IsViewVisible(IntPtr view);
    Guid GetId();
  }
  [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("F31574D6-B682-4CDC-BD56-1827860ABEC6")]
  interface IVirtualDesktopManagerInternal {
    int GetCount();
    void MoveViewToDesktop(IntPtr view, IVirtualDesktop desktop);
    bool CanViewMoveDesktops(IntPtr view);
    IVirtualDesktop GetCurrentDesktop();
    void GetDesktops(out IObjectArray desktops);
    [PreserveSig] int GetAdjacentDesktop(IVirtualDesktop from, int direction, out IVirtualDesktop desktop);
    void SwitchDesktop(IVirtualDesktop desktop);
    IVirtualDesktop CreateDesktop();
    void RemoveDesktop(IVirtualDesktop desktop, IVirtualDesktop fallback);
    IVirtualDesktop FindDesktop(ref Guid desktopid);
  }
  [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("0F3A72B0-4566-487E-9A33-4ED302F6D6CE")]
  interface IVirtualDesktopManagerInternal2 {
    int GetCount();
    void MoveViewToDesktop(IntPtr view, IVirtualDesktop desktop);
    bool CanViewMoveDesktops(IntPtr view);
    IVirtualDesktop GetCurrentDesktop();
    void GetDesktops(out IObjectArray desktops);
    [PreserveSig] int GetAdjacentDesktop(IVirtualDesktop from, int direction, out IVirtualDesktop desktop);
    void SwitchDesktop(IVirtualDesktop desktop);
    IVirtualDesktop CreateDesktop();
    void RemoveDesktop(IVirtualDesktop desktop, IVirtualDesktop fallback);
    IVirtualDesktop FindDesktop(ref Guid desktopid);
    void Unknown1(IVirtualDesktop desktop, out IntPtr o1, out IntPtr o2);
    void SetName(IVirtualDesktop desktop, [MarshalAs(UnmanagedType.HString)] string name);
  }
  [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("1841C6D7-4F9D-42C0-AF41-8747538F10E5")]
  interface IApplicationViewCollection {
    int GetViews(out IObjectArray array);
    int GetViewsByZOrder(out IObjectArray array);
    int GetViewsByAppUserModelId(string id, out IObjectArray array);
    [PreserveSig] int GetViewForHwnd(IntPtr hwnd, out IntPtr view);
  }

  public static class Api {
    static readonly Guid CLSID_ImmersiveShell = new Guid("C2F03A33-21F5-47FA-B4BB-156362A2F239");
    static readonly Guid CLSID_VDMInternal = new Guid("C5E0CDCA-7B6E-41B2-9FC4-D93975CC467B");
    static IServiceProvider10 Shell() {
      return (IServiceProvider10)Activator.CreateInstance(Type.GetTypeFromCLSID(CLSID_ImmersiveShell));
    }
    static IVirtualDesktopManagerInternal Manager() {
      Guid s = CLSID_VDMInternal, i = typeof(IVirtualDesktopManagerInternal).GUID;
      return (IVirtualDesktopManagerInternal)Shell().QueryService(ref s, ref i);
    }
    static IApplicationViewCollection Views() {
      Guid i = typeof(IApplicationViewCollection).GUID;
      return (IApplicationViewCollection)Shell().QueryService(ref i, ref i);
    }
    static List<IVirtualDesktop> Desktops() {
      IObjectArray arr; Manager().GetDesktops(out arr);
      int n; arr.GetCount(out n);
      var list = new List<IVirtualDesktop>();
      Guid iid = typeof(IVirtualDesktop).GUID;
      for (int k = 0; k < n; k++) { object o; arr.GetAt(k, ref iid, out o); list.Add((IVirtualDesktop)o); }
      return list;
    }
    public static Guid[] Ids() {
      var r = new List<Guid>(); foreach (var d in Desktops()) r.Add(d.GetId()); return r.ToArray();
    }
    public static Guid Current() { return Manager().GetCurrentDesktop().GetId(); }
    static IVirtualDesktop Find(Guid id) { return Manager().FindDesktop(ref id); }
    public static Guid Create() { return Manager().CreateDesktop().GetId(); }
    public static string SetName(Guid id, string name) {
      try {
        Guid s = CLSID_VDMInternal, i = typeof(IVirtualDesktopManagerInternal2).GUID;
        var m2 = (IVirtualDesktopManagerInternal2)Shell().QueryService(ref s, ref i);
        m2.SetName(m2.FindDesktop(ref id), name);
        return "";
      } catch (Exception e) { return e.Message; }
    }
    public static void Switch(Guid id) { Manager().SwitchDesktop(Find(id)); }
    public static void Remove(Guid id, Guid fallback) { Manager().RemoveDesktop(Find(id), Find(fallback)); }
    public static string Move(IntPtr hwnd, Guid id) {
      IntPtr view;
      int hr = Views().GetViewForHwnd(hwnd, out view);
      if (hr != 0 || view == IntPtr.Zero) return "no view 0x" + hr.ToString("X");
      try { Manager().MoveViewToDesktop(view, Find(id)); return ""; }
      catch (Exception e) { return e.Message; }
      finally { Marshal.Release(view); }
    }

    delegate bool EnumProc(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc f, IntPtr l);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr h, uint cmd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowTextLength(IntPtr h);
    public static IntPtr[] WindowsOf(uint[] pids) {
      var set = new HashSet<uint>(pids); var r = new List<IntPtr>();
      EnumWindows((h, l) => {
        uint p; GetWindowThreadProcessId(h, out p);
        if (set.Contains(p) && IsWindowVisible(h) && GetWindow(h, 4) == IntPtr.Zero && GetWindowTextLength(h) > 0)
          r.Add(h);
        return true;
      }, IntPtr.Zero);
      return r.ToArray();
    }
  }
}
"@

$regBase = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\VirtualDesktops\Desktops"

function Get-DeskName([guid]$id) {
    $p = Join-Path $regBase ("{" + $id.ToString().ToUpper() + "}")
    try { return (Get-ItemProperty $p -ErrorAction Stop).Name } catch { return "" }
}

function Find-Desk([string]$n) {
    $ids = [VDesk.Api]::Ids()
    if (-not $n -or $n -eq "main") { return $ids[0] }
    foreach ($id in $ids) { if ((Get-DeskName $id) -eq $n) { return $id } }
    return $null
}

function Ensure-Desk([string]$n) {
    $id = Find-Desk $n
    if ($id) { return $id }
    $cur = [VDesk.Api]::Current()
    $id = [VDesk.Api]::Create()
    $err = [VDesk.Api]::SetName($id, $n)
    if ((Get-DeskName $id) -ne $n) {
        # Fallback: write the name where Explorer keeps it (shown after Explorer refreshes).
        $p = Join-Path $regBase ("{" + $id.ToString().ToUpper() + "}")
        if (-not (Test-Path $p)) { New-Item $p -Force | Out-Null }
        Set-ItemProperty $p -Name Name -Value $n
        if ($err) { Write-Output "NOTE: SetName failed ($err), name written to registry" }
    }
    if ([VDesk.Api]::Current() -ne $cur) { [VDesk.Api]::Switch($cur) }
    return $id
}

try {
    switch ($Action) {
        "list" {
            $cur = [VDesk.Api]::Current()
            $i = 0
            foreach ($id in [VDesk.Api]::Ids()) {
                $i++
                $mark = ""; if ($id -eq $cur) { $mark = " *" }
                Write-Output ("DESK: {0} {1} {2}{3}" -f $i, $id, (Get-DeskName $id), $mark)
            }
        }
        "ensure" { Write-Output ("ID: " + (Ensure-Desk $Name)) }
        "switch" {
            $id = if ($Name -and $Name -ne "main") { Ensure-Desk $Name } else { Find-Desk "" }
            [VDesk.Api]::Switch($id)
            Write-Output ("ID: " + $id)
        }
        { $_ -in "move", "movepid" } {
            $id = Ensure-Desk $Name
            if ($Action -eq "movepid") {
                $list = [VDesk.Api]::WindowsOf([uint32[]]($Pids -split "[, ]+" | Where-Object { $_ }))
            } else {
                $list = @($Hwnds -split "[, ]+" | Where-Object { $_ } | ForEach-Object { [IntPtr][int64]$_ })
            }
            foreach ($h in $list) {
                $e = [VDesk.Api]::Move($h, $id)
                if ($e) { Write-Output ("MOVE: {0} FAIL {1}" -f $h, $e) } else { Write-Output ("MOVE: {0} OK" -f $h) }
            }
            Write-Output ("ID: " + $id)
        }
        "remove" {
            $id = Find-Desk $Name
            if ($id -and $Name -and $Name -ne "main") { [VDesk.Api]::Remove($id, (Find-Desk "")) }
        }
        default { throw "Unknown action $Action" }
    }
    Write-Output "RESULT: OK"
} catch {
    Write-Output ("RESULT: FAIL " + $_.Exception.Message)
}
