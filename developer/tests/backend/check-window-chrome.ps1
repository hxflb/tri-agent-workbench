param([Parameter(Mandatory)][string]$HostExe, [switch]$DesktopPixels, [switch]$Light)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -Name Native -Namespace ChromeProbe -MemberDefinition @"
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern int GetWindowLong(System.IntPtr hwnd, int index);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern System.IntPtr GetActiveWindow();
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern System.IntPtr WindowFromPoint(System.Drawing.Point point);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool PrintWindow(System.IntPtr hwnd, System.IntPtr hdc, uint flags);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(System.IntPtr context);
[System.Runtime.InteropServices.DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(System.IntPtr hwnd, int attribute, out uint value, int size);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern System.IntPtr SendMessage(System.IntPtr hwnd, uint msg, System.IntPtr wParam, System.IntPtr lParam);
"@ -ReferencedAssemblies System.Drawing
[void][ChromeProbe.Native]::SetProcessDpiAwarenessContext([IntPtr](-4))
$type = [Reflection.Assembly]::LoadFrom($HostExe).GetType('PanelWindow', $true)
$flags = [Reflection.BindingFlags]'NonPublic,Instance'
$form = [Activator]::CreateInstance($type, $flags, $null, @('http://127.0.0.1:1/'), $null)
$events = [ComponentModel.Component].GetProperty('Events', $flags).GetValue($form, $null)
$shown = [Windows.Forms.Form].GetField('EVENT_SHOWN', [Reflection.BindingFlags]'NonPublic,Static').GetValue($null)
$events.RemoveHandler($shown, $events[$shown])
$sidebar = if ($Light) { [Drawing.ColorTranslator]::FromHtml('#eef3f4') } else { [Drawing.ColorTranslator]::FromHtml('#10191e') }
function Assert-EdgeColor($pixel, $expected, $label) {
    foreach ($channel in @('R','G','B')) {
        if ([Math]::Abs($pixel.$channel - $expected.$channel) -gt 1) { throw "Wrong $label color: $pixel instead of $expected" }
    }
}
function Test-DesktopEdge([Windows.Forms.Form]$Active, [string]$State) {
    $Active.Activate()
    [Windows.Forms.Application]::DoEvents()
    Start-Sleep -Milliseconds 250
    if ([ChromeProbe.Native]::GetActiveWindow() -ne $Active.Handle) { throw "Could not set window activation for $State capture" }
    $padding = 12
    $bounds = [Drawing.Rectangle]::Inflate($form.RectangleToScreen($form.ClientRectangle), $padding, $padding)
    $image = [Drawing.Bitmap]::new($bounds.Width, $bounds.Height)
    $graphics = [Drawing.Graphics]::FromImage($image)
    try {
        $graphics.CopyFromScreen($bounds.Location, [Drawing.Point]::Empty, $bounds.Size)
        foreach ($edge in @('top','bottom','left','right')) {
            foreach ($depth in -$padding..8) {
                $sampleX = if ($edge -eq 'left') { $padding + $depth } elseif ($edge -eq 'right') { $image.Width - $padding - 1 - $depth } else { [int]($image.Width / 2) }
                $sampleY = if ($edge -eq 'top') { $padding + $depth } elseif ($edge -eq 'bottom') { $image.Height - $padding - 1 - $depth } else { [int]($image.Height / 2) }
                $pixel = $image.GetPixel($sampleX, $sampleY)
                if ($depth -lt 0) {
                    if ($pixel.R -gt 68 -or $pixel.G -gt 36 -or $pixel.B -gt 84) { throw "Unexpected pixel outside $State ${edge}: $($pixel.Name) at $depth" }
                } else {
                    Assert-EdgeColor $pixel $sidebar "$State $edge at $depth"
                }
            }
        }
    } finally {
        $graphics.Dispose()
        $image.Dispose()
    }
}

function Test-ClientEdges {
    $bounds = $form.ClientRectangle
    $image = [Drawing.Bitmap]::new($bounds.Width, $bounds.Height)
    $graphics = [Drawing.Graphics]::FromImage($image)
    try {
        $dc = $graphics.GetHdc()
        try {
            if (![ChromeProbe.Native]::PrintWindow($form.Handle, $dc, 2)) { throw 'Window capture failed' }
        } finally { $graphics.ReleaseHdc($dc) }
        foreach ($depth in 0..8) {
            $midX = [int]($bounds.Width / 2)
            $midY = [int]($bounds.Height / 2)
            Assert-EdgeColor ($image.GetPixel($midX, $depth)) $sidebar 'top'
            Assert-EdgeColor ($image.GetPixel($midX, $bounds.Height - 1 - $depth)) $sidebar 'bottom'
            Assert-EdgeColor ($image.GetPixel($depth, $midY)) $sidebar 'left'
            Assert-EdgeColor ($image.GetPixel($bounds.Width - 1 - $depth, $midY)) $sidebar 'right'
        }
    } finally {
        $graphics.Dispose()
        $image.Dispose()
    }
}
$backdrop = $null
$other = $null
try {
    $form.Size = [Drawing.Size]::new(820, 520)
    $form.TopMost = $true
    if ($DesktopPixels) {
        $backdrop = New-Object Windows.Forms.Form
        $backdrop.StartPosition = 'Manual'
        $backdrop.FormBorderStyle = 'None'
        $backdrop.ShowInTaskbar = $false
        $backdrop.TopMost = $true
        $backdrop.BackColor = [Drawing.Color]::FromArgb(64, 32, 80)
        $backdrop.Bounds = [Windows.Forms.Screen]::PrimaryScreen.WorkingArea
        $backdrop.Show()
    }
    $form.Show()
    $theme = $type.GetMethod('ChatMessage', $flags)
    $theme.Invoke($form, @($(if ($Light) { 'panel:theme:light' } else { 'panel:theme:dark' })))
    $split = $type.GetField('split', $flags).GetValue($form)
    $fixture = New-Object Windows.Forms.Panel
    $fixture.Dock = 'Fill'
    $fixture.BackColor = $sidebar
    $split.Panel1.Controls.Add($fixture)
    $fixture.BringToFront()
    if ($split.Left -ne 0 -or $split.Right -ne $form.ClientSize.Width -or $split.Bottom -ne $form.ClientSize.Height) { throw 'Content does not reach the window edges' }
    [Windows.Forms.Application]::DoEvents()
    Start-Sleep -Milliseconds 350
    if ($DesktopPixels) {
        Test-DesktopEdge $form 'active'
        $other = New-Object Windows.Forms.Form
        $other.StartPosition = 'Manual'
        $other.ShowInTaskbar = $false
        $other.TopMost = $true
        $other.Bounds = [Drawing.Rectangle]::new(($form.Left + 65), ($form.Top + 65), 190, 150)
        $other.Show()
        Test-DesktopEdge $other 'inactive'
        Test-DesktopEdge $form 'reactivated'
        Write-Output 'PASS: desktop pixels inside and outside all four edges, active, inactive and reactivated.'
    } else { Test-ClientEdges }
    $windowStyle = [ChromeProbe.Native]::GetWindowLong($form.Handle, -16)
    if (($windowStyle -band 0x00C00000) -ne 0 -or ($windowStyle -band 0x00040000) -eq 0) { throw 'Expected a captionless, resizable window' }
    [uint32]$rendering = 1
    $result = [ChromeProbe.Native]::DwmGetWindowAttribute($form.Handle, 1, [ref]$rendering, 4)
    if ($result -ne 0 -or $rendering -ne 0) { throw 'Native frame rendering remains enabled' }
    $bounds = $form.ClientRectangle
    $right = $bounds.Width - 2; $bottom = $bounds.Height - 2
    foreach ($case in @(@(1,1,13), @(200,1,12), @($right,1,14), @(1,200,10), @($right,200,11), @(1,$bottom,16), @(200,$bottom,15), @($right,$bottom,17))) {
        $point = $form.PointToScreen([Drawing.Point]::new($case[0], $case[1]))
        $packed = (($point.Y -band 65535) -shl 16) -bor ($point.X -band 65535)
        $target = [ChromeProbe.Native]::WindowFromPoint($point)
        $hit = [ChromeProbe.Native]::SendMessage($target, 0x84, [IntPtr]::Zero, [IntPtr]$packed).ToInt32()
        if ($hit -ne $case[2]) { throw "Resize hit returned $hit instead of $($case[2])" }
    }
    $normalBounds = $form.Bounds
    $workArea = [Windows.Forms.Screen]::FromHandle($form.Handle).WorkingArea
    $maximizeButton = $type.GetField('maximizeWindow', $flags).GetValue($form)
    foreach ($step in @('button','button','doubleClick','doubleClick')) {
        $state = if ($form.WindowState -eq 'Normal') { 'Maximized' } else { 'Normal' }
        if ($step -eq 'button') { $maximizeButton.PerformClick() } else {
            $titlePoint = $form.PointToScreen([Drawing.Point]::new(210, 18))
            $packed = (($titlePoint.Y -band 65535) -shl 16) -bor ($titlePoint.X -band 65535)
            [void][ChromeProbe.Native]::SendMessage($form.Handle, 0xA3, [IntPtr]2, [IntPtr]$packed)
        }
        [Windows.Forms.Application]::DoEvents()
        $expectedBounds = if ($state -eq 'Normal') { $normalBounds } else { $workArea }
        if ($form.WindowState -ne $state -or $form.Bounds -ne $expectedBounds -or $form.RectangleToScreen($form.ClientRectangle) -ne $expectedBounds) {
            throw "${step}: expected $state $expectedBounds, got $($form.WindowState) $($form.Bounds)"
        }
        [uint32]$corners = 0
        $result = [ChromeProbe.Native]::DwmGetWindowAttribute($form.Handle, 33, [ref]$corners, 4)
        if ($result -eq 0 -and $corners -ne $(if ($state -eq 'Maximized') { 1 } else { 2 })) { throw "Wrong corner preference in ${state}: $corners" }
        if ($DesktopPixels -and $state -eq 'Maximized') {
            Start-Sleep -Milliseconds 250
            $cornerImage = [Drawing.Bitmap]::new(12, 12)
            $cornerGraphics = [Drawing.Graphics]::FromImage($cornerImage)
            try {
                foreach ($left in @($workArea.Left, ($workArea.Right - 12))) {
                    foreach ($top in @($workArea.Top, ($workArea.Bottom - 12))) {
                        $cornerGraphics.CopyFromScreen($left, $top, 0, 0, $cornerImage.Size)
                        $sampleX = if ($left -eq $workArea.Left) { 0 } else { 11 }
                        $sampleY = if ($top -eq $workArea.Top) { 0 } else { 11 }
                        Assert-EdgeColor ($cornerImage.GetPixel($sampleX, $sampleY)) ($cornerImage.GetPixel(6, 6)) "maximized corner at $left,$top"
                    }
                }
            } finally { $cornerGraphics.Dispose(); $cornerImage.Dispose() }
        }
        foreach ($name in @('minimizeWindow','maximizeWindow','closeWindow')) {
            $button = $type.GetField($name, $flags).GetValue($form)
            if ($button.Top -ne 0 -or $button.Bottom -ne $split.Top) { throw "Caption button not flush in ${state}: $name" }
            $point = $button.PointToScreen([Drawing.Point]::new([int]($button.Width / 2), 0))
            if ([ChromeProbe.Native]::WindowFromPoint($point) -ne $button.Handle) { throw "Top of button not clickable in ${state}: $name" }
        }
        if ($button.Right -ne $form.ClientSize.Width) { throw "Close button inset in $state" }
    }
    Write-Output 'PASS: flush caption buttons in normal/maximized/restored states, all eight resize regions.'
} finally {
    if ($other) { $other.Dispose() }
    $form.Dispose()
    if ($backdrop) { $backdrop.Dispose() }
}
