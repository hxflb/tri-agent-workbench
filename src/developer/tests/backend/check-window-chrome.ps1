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
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern uint GetDpiForWindow(System.IntPtr hwnd);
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
        $minimize = $type.GetField('minimizeWindow', $flags).GetValue($form)
        $sidebarButton = $type.GetField('sidebarWindow', $flags).GetValue($form)
        foreach ($y in 0..($form.Padding.Top - 1)) {
            foreach ($x in ($sidebarButton.Right)..([Math]::Min($minimize.Left - 1, $sidebarButton.Right + 140))) {
                Assert-EdgeColor ($image.GetPixel($x, $y)) $sidebar 'blank caption'
            }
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
    function Test-RightScrollbar($container) {
        $edgeScrollbar = New-Object Windows.Forms.VScrollBar
        $edgeScrollbar.Dock = 'Right'
        $container.Controls.Add($edgeScrollbar)
        $edgeScrollbar.BringToFront()
        try {
            [Windows.Forms.Application]::DoEvents()
            $track = $edgeScrollbar.PointToScreen([Drawing.Point]::new(($edgeScrollbar.Width - 1), 120))
            $edge = $form.PointToScreen([Drawing.Point]::new(($form.ClientSize.Width - 1), 0))
            foreach ($sample in @(@($track.X, $edgeScrollbar.Handle, 1), @($edge.X, $null, 11))) {
                $point = [Drawing.Point]::new($sample[0], $track.Y)
                $packed = (($point.Y -band 65535) -shl 16) -bor ($point.X -band 65535)
                $target = [ChromeProbe.Native]::WindowFromPoint($point)
                $hit = [ChromeProbe.Native]::SendMessage($target, 0x84, [IntPtr]::Zero, [IntPtr]$packed).ToInt32()
                if (($sample[1] -and $target -ne $sample[1]) -or $hit -ne $sample[2]) {
                    throw 'Scrollbar and window resize grip must have separate hit areas'
                }
            }
        } finally { $edgeScrollbar.Dispose() }
    }
    Test-RightScrollbar $fixture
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
        foreach ($name in @('sidebarWindow','minimizeWindow','maximizeWindow','closeWindow')) {
            $button = $type.GetField($name, $flags).GetValue($form)
            if ($button.Top -ne 0 -or $button.Bottom -ne $split.Top) { throw "Caption button not flush in ${state}: $name" }
            $point = $button.PointToScreen([Drawing.Point]::new([int]($button.Width / 2), 0))
            if ([ChromeProbe.Native]::WindowFromPoint($point) -ne $button.Handle) { throw "Top of button not clickable in ${state}: $name" }
        }
        if ($button.Right -ne $form.ClientSize.Width) { throw "Close button inset in $state" }
    }
    Write-Output 'PASS: flush caption buttons, resize regions, and scrollbar hit testing at the right edge.'
    $dpi = [ChromeProbe.Native]::GetDpiForWindow($form.Handle)
    $form.Width = [int][Math]::Round(1340 * $dpi / 96)
    $chatMessage = $type.GetMethod('ChatMessage', $flags)
    $sidebarButton = $type.GetField('sidebarWindow', $flags).GetValue($form)
    if ($sidebarButton.Left -ne 0 -or !$sidebarButton.Expanded -or $sidebarButton.AccessibleName -ne '收起历史会话栏') { throw 'Expected the sidebar toggle at the top left' }
    $sidebarTip = $type.GetField('paneHint', $flags).GetValue($form)
    $showPaneHint = $type.GetMethod('ShowPaneHint', $flags)
    $paintFace = $sidebarButton.GetType().GetMethod('PaintFace', $flags)
    $hover = if ($Light) { '#e1ebed' } else { '#2c4149' }
    $pressed = if ($Light) { '#d6e2e5' } else { '#32444c' }
    $face = [Drawing.Bitmap]::new($sidebarButton.Width, $sidebarButton.Height)
    $graphics = [Drawing.Graphics]::FromImage($face)
    try {
        $inset = [Math]::Round(4 * $sidebarButton.Height / 34)
        foreach ($isPressed in @($false, $true)) {
            $paintFace.Invoke($sidebarButton, @($graphics, $true, $isPressed))
            $fill = if ($isPressed) { $pressed } else { $hover }
            Assert-EdgeColor ($face.GetPixel($inset, $inset)) $sidebar 'sidebar button rounded corner'
            Assert-EdgeColor ($face.GetPixel(0, [int]($face.Height / 2))) $sidebar 'sidebar button gutter'
            Assert-EdgeColor ($face.GetPixel([int]($face.Width / 2), [int]($face.Height / 2))) ([Drawing.ColorTranslator]::FromHtml($fill)) 'sidebar button highlight'
        }
    } finally { $graphics.Dispose(); $face.Dispose() }
    $activeBeforeHint = [ChromeProbe.Native]::GetActiveWindow()
    $showPaneHint.Invoke($form, @($sidebarButton))
    [Windows.Forms.Application]::DoEvents()
    $buttonBottom = $form.PointToScreen([Drawing.Point]::new(0, $sidebarButton.Bottom)).Y
    if (!$sidebarTip.Visible -or $sidebarTip.Owner -ne $form -or $sidebarTip.ShowInTaskbar -or
        [ChromeProbe.Native]::GetActiveWindow() -ne $activeBeforeHint -or
        $sidebarTip.Text -ne $sidebarButton.AccessibleName -or $sidebarTip.Top -le $buttonBottom -or
        !$sidebarTip.Region -or $sidebarTip.Region.IsVisible(0, 0) -or !$sidebarTip.Region.IsVisible([int]($sidebarTip.Width / 2), 1)) {
        throw 'Expected an owned, nonactivating rounded sidebar hint below the button'
    }
    $hintCenter = $sidebarTip.PointToScreen([Drawing.Point]::new([int]($sidebarTip.Width / 2), [int]($sidebarTip.Height / 2)))
    if ([ChromeProbe.Native]::WindowFromPoint($hintCenter) -ne $sidebarTip.Handle -or
        [ChromeProbe.Native]::WindowFromPoint($sidebarTip.Location) -eq $sidebarTip.Handle) {
        throw 'Expected the sidebar hint to overlay the client area with clipped corners'
    }
    $sidebarButton.PerformClick()
    if ($sidebarButton.Expanded -or $sidebarButton.AccessibleName -ne '打开历史会话栏') { throw 'Sidebar toggle did not collapse' }
    if ($sidebarTip.Visible) { throw 'Toggling the sidebar should dismiss its hint' }
    $showPaneHint.Invoke($form, @($sidebarButton))
    if ($sidebarTip.Text -ne $sidebarButton.AccessibleName) { throw 'The sidebar hint should reflect the collapsed state' }
    $chatMessage.Invoke($form, @('panel:settings'))
    if ($sidebarButton.Visible) { throw 'Sidebar toggle should be hidden in settings' }
    $chatMessage.Invoke($form, @(''))
    if (!$sidebarButton.Visible -or $sidebarButton.Expanded) { throw 'Opening the workbench should preserve the sidebar state' }
    $sidebarButton.PerformClick()
    if (!$sidebarButton.Expanded) { throw 'Sidebar toggle did not reopen' }
    $closedMinimumWidth = $form.MinimumSize.Width
    $chatMessage.Invoke($form, @('panel:toggle'))
    $rightFrame = $type.GetField('rightFrame', $flags).GetValue($form)
    $content = $rightFrame.Controls[0]
    Test-RightScrollbar $content
    $tabs = $content.Controls[0].Controls[0]
    $collapse = $tabs.GetType().GetField('Collapse').GetValue($tabs)
    $showPaneHint.Invoke($form, @($collapse))
    [Windows.Forms.Application]::DoEvents()
    $rightHintEdge = $collapse.PointToScreen([Drawing.Point]::new($collapse.Width, $collapse.Height))
    if (!$sidebarTip.Visible -or $sidebarTip.Text -ne '收起右栏' -or
        $sidebarTip.Right -ne $rightHintEdge.X -or $sidebarTip.Top -le $rightHintEdge.Y -or $sidebarTip.Region.IsVisible(0, 0)) {
        throw 'The right collapse button must use the same rounded pane hint, aligned inside the right edge'
    }
    $type.GetMethod('HidePaneHint', $flags).Invoke($form, @())
    $blank = $tabs.SelectedTab
    $search = $blank.Address.Parent
    $launcher = $search.Parent
    $terminal = $blank.OpenTerminal
    $openFile = $blank.OpenFile
    $layout = {
        if ($search.GetType().Name -ne 'LauncherSearch' -or [Math]::Abs(2 * $launcher.Left + $launcher.Width - $launcher.Parent.ClientSize.Width) -gt 1 -or
            $terminal.Text -ne '终端' -or $openFile.Text -ne '文件' -or $terminal.Width -ne $openFile.Width -or
            $terminal.Height -ne [Math]::Floor((42 * $dpi + 48) / 96) -or $openFile.Height -ne $terminal.Height -or
            $terminal.Top -ne $openFile.Top -or $terminal.Right -ge $openFile.Left -or $openFile.Right -gt $openFile.Parent.ClientSize.Width -or
            $terminal.Parent.Top -lt $search.Bottom -or !$openFile.Visible -or !$terminal.Visible) {
            throw 'New tab must center the capsule field above the two visible actions'
        }
    }
    & $layout
    $searchImage = [Drawing.Bitmap]::new($search.Width, $search.Height)
    try {
        $search.DrawToBitmap($searchImage, $search.ClientRectangle)
        $pill = $search.GetType().GetProperty('PillBounds', $flags).GetValue($search, $null)
        Assert-EdgeColor ($searchImage.GetPixel($pill.Left, $pill.Top)) $search.BackColor 'transparent pill corner'
        $centerX = [int]($search.Width / 2)
        $centerY = $pill.Top + [int]($pill.Height / 2)
        $near = [int][Math]::Max(1, [Math]::Round(2 * $dpi / 96))
        $far = [int][Math]::Round(7 * $dpi / 96)
        $shadow = $search.GetType().GetField('shadow', $flags).GetValue($search)
        $above = $shadow.GetPixel($centerX, $pill.Top - $near).A
        $below = $shadow.GetPixel($centerX, $pill.Bottom + $near).A
        $faded = $shadow.GetPixel($centerX, $pill.Bottom + $far).A
        $side = $shadow.GetPixel(($pill.Left - $near), $centerY).A
        if ($side -le 0 -or $above -le 0 -or $below -le $above -or $below -gt 30 -or $faded -le 0 -or $faded -ge $below -or
            $searchImage.GetPixel($centerX, $pill.Bottom + $near).B -ge $search.BackColor.B) {
            throw "Expected a soft, downward shadow around the search pill: above=$above below=$below side=$side faded=$faded"
        }
    } finally { $searchImage.Dispose() }
    $selectedId = $type.GetField('selected', $flags).GetValue($form)
    $pane = $type.GetField('panes', $flags).GetValue($form)[$selectedId]
    $savedOut = [Console]::Out
    $captured = New-Object IO.StringWriter
    try {
        [Console]::SetOut($captured)
        $type.GetMethod('OpenFileInBlank', $flags).Invoke($form, @($pane, $blank, 'C:\example.txt', $null))
        $request = $captured.ToString() | ConvertFrom-Json
        if (!$request.user_file -or $request.path -ne 'C:\example.txt' -or $request.tab_id -ne $blank.Id -or
            !$blank.Address.ReadOnly -or $terminal.Enabled -or $openFile.Enabled) { throw 'File action must use the existing preview route and guard against duplicate submissions' }
    } finally { [Console]::SetOut($savedOut); $captured.Dispose() }
    $type.GetMethod('SetBlankPending', [Reflection.BindingFlags]'NonPublic,Static').Invoke($null, @($blank, $null))
    $expectedHeight = [Math]::Floor((48 * $dpi + 48) / 96)
    foreach ($distance in @($split.Panel1MinSize, $split.SplitterDistance, ($split.Width - $split.Panel2MinSize - $split.SplitterWidth))) {
        $split.SplitterDistance = $distance
        [Windows.Forms.Application]::DoEvents()
        if ($split.Panel2Collapsed -or !$rightFrame.Visible -or $rightFrame.Height -ne $split.Height) { throw 'Expanded panel should reach the window bottom' }
        if ($tabs.Padding.Top -ne $expectedHeight -or $content.Top -ne [Math]::Max(1, [Math]::Floor($dpi / 96))) {
            throw 'Right tab strip should align with the 48px conversation header'
        }
        $edge = $rightFrame.PointToScreen([Drawing.Point]::new($rightFrame.Width, $rightFrame.Height))
        $windowEdge = $form.PointToScreen([Drawing.Point]::new($form.ClientSize.Width, $form.ClientSize.Height))
        if ($edge -ne $windowEdge -or $content.Region -or $content.Right -ne ($rightFrame.Width - $rightFrame.Padding.Right)) {
            throw 'Expanded panel should have square corners and a border flush with the right window edge'
        }
        if ($collapse.AccessibleName -ne '收起右栏' -or $collapse.Width -ne $collapse.Height -or ($tabs.Width - $collapse.Right) -gt 8 * $dpi / 96) {
            throw 'The matching collapse icon must be at the far right of the tab strip'
        }
        if ($content.Left -lt 1) { throw 'Right pane must reserve space for its divider' }
        $image = [Drawing.Bitmap]::new($rightFrame.Width, $rightFrame.Height)
        try {
            $rightFrame.DrawToBitmap($image, $rightFrame.ClientRectangle)
            foreach ($y in @(1, [int]($rightFrame.Height / 2), ($rightFrame.Height - 2))) {
                Assert-EdgeColor ($image.GetPixel(0, $y)) $rightFrame.BackColor 'right pane divider'
            }
        } finally { $image.Dispose() }
        $image = [Drawing.Bitmap]::new($split.Width, $split.Height)
        try {
            $split.DrawToBitmap($image, $split.ClientRectangle)
            $seam = $split.SplitterRectangle
            $headerBottom = $content.Top + $expectedHeight - 1
            foreach ($column in $seam.Left..($split.Panel2.Left + $content.Left)) {
                Assert-EdgeColor ($image.GetPixel($column, $headerBottom)) $rightFrame.BackColor 'header seam'
            }
        } finally { $image.Dispose() }
    }
    $wideWidth = $form.Width
    $split.SplitterDistance = $split.Width - [int][Math]::Round(550 * $dpi / 96) - $split.SplitterWidth
    $preferredRightWidth = $split.Panel2.Width
    $form.Width = [int][Math]::Round(900 * $dpi / 96)
    [Windows.Forms.Application]::DoEvents()
    if ($split.Panel2Collapsed -or $split.Panel1.Width -lt $split.Panel1MinSize -or $split.Panel2.Width -lt $split.Panel2MinSize -or $split.Panel2.Right -ne $split.ClientSize.Width) {
        throw 'Narrow three-column layout must preserve conversation space without clipping the right pane'
    }
    $chatView = $type.GetField('chat', $flags).GetValue($form)
    $form.Width = $closedMinimumWidth
    [Windows.Forms.Application]::DoEvents()
    if ($form.Width -ne $form.MinimumSize.Width -or $form.Width -le $closedMinimumWidth -or
        $split.Panel2Collapsed -or !$tabs.Visible -or $collapse.Right -gt $tabs.ClientSize.Width -or
        $split.Panel1.Width -lt $split.Panel1MinSize -or $chatView.Width -ne $split.Panel1.Width -or
        $split.Panel2.Width -lt $split.Panel2MinSize -or $split.Panel2.Right -ne $split.ClientSize.Width) {
        throw "Expanded minimum layout: form=$($form.Width)/$($form.MinimumSize.Width), closed minimum=$closedMinimumWidth, split=$($split.Width), chat=$($chatView.Width), left=$($split.Panel1.Width)/$($split.Panel1MinSize), right=$($split.Panel2.Width)/$($split.Panel2MinSize) edge=$($split.Panel2.Right), collapsed=$($split.Panel2Collapsed), tabs=$($tabs.Visible), button=$($collapse.Right)/$($tabs.ClientSize.Width)"
    }
    & $layout
    Write-Output 'PASS: centered new-tab capsule and action buttons at normal and minimum widths.'
    $nearMinimum = $form.MinimumSize.Width
    $rightWidths = [Collections.Generic.List[int]]::new()
    $recordWidth = [EventHandler]{ param($sender, $args) $rightWidths.Add($sender.Width) }
    $rightFrame.add_SizeChanged($recordWidth)
    try {
        for ($width = $nearMinimum + 16; $width -ge $nearMinimum; $width--) {
            $rightWidths.Clear()
            $form.Width = $width
            [Windows.Forms.Application]::DoEvents()
            if ($rightWidths.Count -gt 1 -or !$tabs.Visible -or $split.Panel2.Right -ne $split.ClientSize.Width -or
                $split.Panel1.Width -lt $split.Panel1MinSize -or $split.Panel2.Width -lt $split.Panel2MinSize) {
                throw "Unstable right pane at window width ${width}: $rightWidths"
            }
        }
    } finally { $rightFrame.remove_SizeChanged($recordWidth) }
    $form.Width = $wideWidth
    [Windows.Forms.Application]::DoEvents()
    if ($split.Panel2Collapsed -or !$tabs.Visible -or $split.Panel2.Width -ne $preferredRightWidth) { throw 'Widening the window must restore the same tabs and preferred panel width' }
    function Send-SplitMouse([int]$message, [int]$buttons, [int]$x) {
        [void][ChromeProbe.Native]::SendMessage($split.Handle, $message, [IntPtr]$buttons, [IntPtr]((100 -shl 16) -bor $x))
    }
    $form.Width = $nearMinimum
    Send-SplitMouse 0x0201 1 ($split.SplitterDistance + 1)
    Send-SplitMouse 0x0202 0 ($split.SplitterDistance + 40)
    if ($split.Capture -or $split.Panel2.Width -ne $split.Panel2MinSize) { throw 'Divider must not move at the exact minimum' }
    $form.Width = $nearMinimum + 16
    $start = $split.SplitterDistance + 1
    Send-SplitMouse 0x0201 1 $start
    if (!$split.Capture) { throw 'Divider did not capture the drag' }
    Send-SplitMouse 0x0200 1 ($start + 40)
    if ($split.Panel2.Width -ne $split.Panel2MinSize) { throw 'Dragging must resize live and clamp the right pane to its minimum' }
    $stopped = $split.SplitterDistance
    Send-SplitMouse 0x0202 0 $start
    if ($split.Capture -or $split.SplitterDistance -ne $stopped) { throw 'Mouse-up must release capture without moving the divider from its last live position' }
    Send-SplitMouse 0x0200 0 $start
    if ($split.SplitterDistance -ne $stopped -or !$tabs.Visible) { throw 'Moving after release must not resize or close the tab' }
    $form.Width = $wideWidth
    Write-Output 'PASS: right pane sizes once per step near minimum and clamps/releases divider drag.'
    $collapse.PerformClick()
    if (!$split.Panel2Collapsed -or $form.MinimumSize.Width -ne $closedMinimumWidth) { throw 'Closing the right pane must restore the original minimum width' }
    foreach ($width in @(($wideWidth - 23), ($wideWidth - 61), [int][Math]::Round(990 * $dpi / 96), $form.MinimumSize.Width, $wideWidth)) {
        $form.Width = $width
        [Windows.Forms.Application]::DoEvents()
        if ($split.Panel1.Width -ne $split.ClientSize.Width -or $chatView.Width -ne ($split.ClientSize.Width - $split.Panel1.Padding.Right)) {
            throw "Chat viewport clipped while resizing with the pane closed: split=$($split.Width), left=$($split.Panel1.Width), webview=$($chatView.Width)"
        }
    }
    if (!$split.Panel2Collapsed) { throw 'A manually closed right pane must stay closed after resizing' }
    $form.Width = $closedMinimumWidth
    $chatMessage.Invoke($form, @('panel:toggle'))
    [Windows.Forms.Application]::DoEvents()
    if ($split.Panel2Collapsed -or !$tabs.Visible -or $split.Panel2.Right -ne $split.ClientSize.Width -or $form.Width -lt $form.MinimumSize.Width) {
        throw 'Opening the right pane at the closed minimum must widen the window without clipping the right pane'
    }
    $collapse.PerformClick()
    Write-Output 'PASS: right pane collapse button and continuous divider at different widths.'
    $chatMessage.Invoke($form, @('panel:toggle'))
    $pane = $content.Controls[0]
    $type.GetMethod('NewBlank', $flags).Invoke($form, @($pane))
    function Click-SelectedTabClose {
        $tabType = $tabs.GetType()
        $tab = $tabType.GetMethod('LayoutTabs', $flags).Invoke($tabs, @()) | Where-Object { $_.Key -eq $tabs.SelectedTab }
        $bounds = $tabType.GetMethod('CloseBounds', $flags).Invoke($tabs, @($tab.Value))
        $mouse = [Windows.Forms.MouseEventArgs]::new('Left', 1, ($bounds.Left + 1), ($bounds.Top + 1), 0)
        $tabType.GetMethod('OnMouseClick', $flags).Invoke($tabs, @($mouse))
        [Windows.Forms.Application]::DoEvents()
    }
    if (!$tabs.SelectedTab.Address.Focus()) { throw 'Could not focus the search field before closing a tab' }
    Click-SelectedTabClose
    if ($tabs.PageCount -ne 1 -or !$tabs.Focused -or $split.Panel2Collapsed) { throw 'Closing a focused tab should keep focus in the tab strip' }
    Click-SelectedTabClose
    if ($tabs.PageCount -ne 0 -or !$split.Panel1.Focused -or !$split.Panel2Collapsed) { throw 'Closing the last focused tab should return focus to the chat surface' }
    Write-Output 'PASS: closing focused tabs does not send focus to the first WebView button.'
    $tray = $type.GetField('trayIcon', $flags).GetValue($form)
    $menu = $tray.ContextMenuStrip
    if (!$menu -or $menu.Items.Count -ne 3 -or $menu.Items[1] -isnot [Windows.Forms.ToolStripSeparator] -or $menu.Renderer.GetType().Name -ne 'WorkbenchMenuRenderer') {
        throw 'Tray should use the Workbench menu with Open and Exit separated by a divider'
    }
    $surface = if ($Light) { '#ffffff' } else { '#1c292f' }
    $text = if ($Light) { '#1b3039' } else { '#e4eef0' }
    Assert-EdgeColor $menu.BackColor ([Drawing.ColorTranslator]::FromHtml($surface)) 'tray surface'
    Assert-EdgeColor $menu.ForeColor ([Drawing.ColorTranslator]::FromHtml($text)) 'tray text'
    $form.Close()
    if ($form.IsDisposed -or $form.Visible -or !$tray.Visible) { throw 'Close should hide the window and keep the tray icon' }
    $menu.Show($form.Bounds.Location)
    [Windows.Forms.Application]::DoEvents()
    if (!$menu.Visible -or $menu.Items[0].Bounds.Right -gt $menu.ClientSize.Width) { throw 'The styled tray menu did not open with a fitting row' }
    foreach ($corner in @([Drawing.Point]::new(1,1), [Drawing.Point]::new(($menu.Width - 2),1), [Drawing.Point]::new(1,($menu.Height - 2)), [Drawing.Point]::new(($menu.Width - 2),($menu.Height - 2)))) {
        if ([ChromeProbe.Native]::WindowFromPoint($menu.PointToScreen($corner)) -eq $menu.Handle) { throw "Tray window still covers corner $corner" }
    }
    $exitItem = $menu.Items[2]
    $exitItem.Select()
    $hover = if ($Light) { '#e1ebed' } else { '#2c4149' }
    $menuImage = [Drawing.Bitmap]::new($menu.Width, $menu.Height)
    try {
        $menu.DrawToBitmap($menuImage, $menu.ClientRectangle)
        $row = $exitItem.Bounds
        $middle = $row.Top + [int]($row.Height / 2)
        Assert-EdgeColor ($menuImage.GetPixel(($row.Right - 3), $middle)) $menu.BackColor 'tray hover gutter'
        Assert-EdgeColor ($menuImage.GetPixel(($row.Right - 20), $middle)) ([Drawing.ColorTranslator]::FromHtml($hover)) 'tray hover fill'
    } finally { $menuImage.Dispose() }
    $menu.Close()
    $menu.Items[0].PerformClick()
    $sidebarButton.PerformClick()
    if ($sidebarButton.Expanded) { throw 'Expected the sidebar to be collapsed before relaunch' }
    $form.Close()
    $signal = [Threading.EventWaitHandle]::new($false, [Threading.EventResetMode]::AutoReset)
    $listener = $null
    try {
        $listener = $type.GetMethod('ListenForActivation', $flags).Invoke($form, @($signal))
        [void]$signal.Set()
        $timer = [Diagnostics.Stopwatch]::StartNew()
        while (!$form.Visible -and $timer.ElapsedMilliseconds -lt 3000) {
            [Windows.Forms.Application]::DoEvents()
            Start-Sleep -Milliseconds 20
        }
        if (!$form.Visible -or $sidebarButton.Expanded) { throw 'Relaunch must restore the hidden window without overriding manual sidebar state' }
        $form.Close()
    } finally {
        if ($listener) { $listener.Dispose() }
        $signal.Dispose()
    }
    $menu.Items[0].PerformClick()
    if (!$form.Visible -or $sidebarButton.Expanded) { throw 'Tray Open should restore the window without overriding manual sidebar state' }
    $form.Close()
    $menu.Items[2].PerformClick()
    if (!$form.IsDisposed -or $tray.Visible) { throw 'Tray Exit should dispose the window and remove the icon' }
    Write-Output 'PASS: close to tray, restore from tray, exit from tray.'
} finally {
    if ($other) { $other.Dispose() }
    $form.Dispose()
    if ($backdrop) { $backdrop.Dispose() }
}
