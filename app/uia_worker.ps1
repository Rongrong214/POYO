Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
# Per-Monitor V2 DPI awareness so BoundingRectangle matches physical screen coords on 125%/150%/200% laptops
try {
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class PoyoUiaDpi {
    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
}
"@ -ErrorAction SilentlyContinue
    if (-not [PoyoUiaDpi]::SetProcessDpiAwarenessContext([IntPtr](-4))) {
        [void][PoyoUiaDpi]::SetProcessDPIAware()
    }
} catch { }
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$allowedTypes = @{
    'ControlType.Button'      = 'Button'
    'ControlType.Edit'        = 'Edit'
    'ControlType.Document'    = 'Edit'
    'ControlType.TabItem'     = 'Tab'
    'ControlType.Hyperlink'   = 'Link'
    'ControlType.MenuItem'    = 'Menu'
    'ControlType.ListItem'    = 'Item'
    'ControlType.CheckBox'    = 'Check'
    'ControlType.RadioButton' = 'Radio'
    'ControlType.ComboBox'    = 'Combo'
}

[Console]::Out.WriteLine('READY')
[Console]::Out.Flush()

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $line = $line.Trim()
    if ($line -eq 'QUIT') { break }
    $parts = $line -split ','
    if ($parts.Length -lt 3) {
        [Console]::Out.WriteLine('[]')
        [Console]::Out.Flush()
        continue
    }
    $hwndVal = [int64]$parts[0]
    $sw = [double]$parts[1]
    $sh = [double]$parts[2]
    $out = New-Object System.Collections.ArrayList
    try {
        $el = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$hwndVal)
        if ($null -ne $el) {
            $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
            $q = New-Object System.Collections.Queue
            $q.Enqueue([PSCustomObject]@{ El = $el; Depth = 0 })
            $seen = @{}
            $visited = 0
            $swTimer = [System.Diagnostics.Stopwatch]::StartNew()
            while ($q.Count -gt 0 -and $out.Count -lt 38 -and $visited -lt 360 -and $swTimer.ElapsedMilliseconds -lt 550) {
                $item = $q.Dequeue()
                $cur = $item.El
                $depth = $item.Depth
                $visited++
                try {
                    if ($depth -gt 0 -and -not $cur.Current.IsOffscreen) {
                        $ct = $cur.Current.ControlType.ProgrammaticName
                        if ($allowedTypes.ContainsKey($ct)) {
                            $name = (($cur.Current.Name + '') -replace '\s+', ' ').Trim()
                            if ($name.Length -gt 0 -and $name.Length -le 48) {
                                $r = $cur.Current.BoundingRectangle
                                if (-not [double]::IsInfinity($r.Left) -and $r.Width -ge 8 -and $r.Height -ge 8) {
                                    $cx = [int][Math]::Round((($r.Left + $r.Width / 2.0) / $sw) * 1000.0)
                                    $cy = [int][Math]::Round((($r.Top + $r.Height / 2.0) / $sh) * 1000.0)
                                    if ($cx -ge 0 -and $cx -le 1000 -and $cy -ge 0 -and $cy -le 1000) {
                                        $key = "$name|$cx|$cy"
                                        if (-not $seen.ContainsKey($key)) {
                                            $seen[$key] = $true
                                            [void]$out.Add([PSCustomObject]@{
                                                name = $name
                                                type = $allowedTypes[$ct]
                                                x = $cx
                                                y = $cy
                                            })
                                        }
                                    }
                                }
                            }
                        }
                    }
                    if ($depth -lt 12) {
                        $child = $walker.GetFirstChild($cur)
                        $sibCount = 0
                        while ($null -ne $child -and $sibCount -lt 50 -and $swTimer.ElapsedMilliseconds -lt 550) {
                            $q.Enqueue([PSCustomObject]@{ El = $child; Depth = ($depth + 1) })
                            $child = $walker.GetNextSibling($child)
                            $sibCount++
                        }
                    }
                } catch { }
            }
        }
    } catch { }
    if ($out.Count -eq 0) {
        [Console]::Out.WriteLine('[]')
    } else {
        $json = ConvertTo-Json -InputObject @($out) -Compress -Depth 3
        [Console]::Out.WriteLine($json)
    }
    [Console]::Out.Flush()
}
