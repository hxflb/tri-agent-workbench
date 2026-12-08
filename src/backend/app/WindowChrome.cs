using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Runtime.InteropServices;
using System.Windows.Forms;

partial class PanelWindow {
    const int NonClientCalcSize = 0x0083;
    const int NonClientHitTest = 0x0084;
    const int NonClientPaint = 0x0085;
    const int NonClientActivate = 0x0086;
    const int NativeCaptionStyle = 0x00C00000;
    const int NativeResizeStyle = 0x00040000;
    const int GetMinMaxInfoMessage = 0x0024;
    const int WindowPositionChangedMessage = 0x0047;
    const int DpiChangedMessage = 0x02E0;
    const int DwmCompositionChangedMessage = 0x031E;
    const int DwmNcRenderingPolicyAttribute = 2;
    const int DwmCornerPreferenceAttribute = 33;
    const int DwmBorderColorAttribute = 34;
    const uint DwmSquareCorners = 1;
    const uint DwmRoundCorners = 2;
    const uint DwmNcRenderingDisabled = 1;
    const uint DwmNoBorderColor = 0xFFFFFFFE;
    const int ClientHit = 1;
    const int CaptionHit = 2;
    const int LeftHit = 10, RightHit = 11, TopHit = 12, TopLeftHit = 13, TopRightHit = 14;
    const int BottomHit = 15, BottomLeftHit = 16, BottomRightHit = 17;
    CaptionButton sidebarWindow, minimizeWindow, maximizeWindow, closeWindow;
    bool sidebarExpanded = true;
    ResizeSurface resizeSurface;
    bool calculatingClientBounds;
    readonly ToolTip captionTips = new ToolTip();
    readonly PaneHint paneHint = new PaneHint();
    readonly Timer paneHintDelay = new Timer { Interval = 500 };
    Button paneHintAnchor;

    [StructLayout(LayoutKind.Sequential)]
    struct MinMaxInfo {
        public Point Reserved, MaxSize, MaxPosition, MinTrackSize, MaxTrackSize;
    }

    [DllImport("user32.dll")]
    static extern uint GetDpiForWindow(IntPtr window);

    [DllImport("user32.dll")]
    static extern bool SetLayeredWindowAttributes(IntPtr window, uint color, byte alpha, uint flags);

    [DllImport("user32.dll")]
    static extern IntPtr SendMessage(IntPtr window, int message, IntPtr wParam, IntPtr lParam);

    [DllImport("dwmapi.dll")]
    static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref uint value, int size);

    protected override CreateParams CreateParams {
        get {
            var parameters = base.CreateParams;
            parameters.Style &= ~NativeCaptionStyle;
            if (calculatingClientBounds) parameters.Style &= ~NativeResizeStyle;
            return parameters;
        }
    }

    sealed class ResizeSurface : Control {
        readonly PanelWindow owner;
        public ResizeSurface(PanelWindow owner) {
            this.owner = owner;
            TabStop = false;
            SetStyle(ControlStyles.Selectable, false);
            BackColor = Color.Black;
        }
        protected override CreateParams CreateParams {
            get {
                var parameters = base.CreateParams;
                parameters.ExStyle |= 0x00080000; // WS_EX_LAYERED
                return parameters;
            }
        }
        protected override void OnHandleCreated(EventArgs args) {
            base.OnHandleCreated(args);
            SetLayeredWindowAttributes(Handle, 0, 1, 2);
        }
        public void LayoutEdges(int edge, int titleHeight, int rightGrip) {
            Visible = edge > 0;
            if (edge == 0) return;
            Bounds = owner.ClientRectangle;
            var frame = new Region(ClientRectangle);
            frame.Exclude(new Rectangle(edge, edge, Math.Max(0, Width - 2 * edge), Math.Max(0, Height - 2 * edge)));
            frame.Exclude(new Rectangle(edge, 0, Math.Max(0, Width - 2 * edge), titleHeight));
            frame.Exclude(new Rectangle(Width - edge, titleHeight, edge - rightGrip, Math.Max(0, Height - titleHeight - edge)));
            Region = frame;
        }
        protected override void WndProc(ref Message message) {
            if (message.Msg == NonClientHitTest || message.Msg == 0x00A1) {
                message.Result = SendMessage(owner.Handle, message.Msg, message.WParam, message.LParam);
                return;
            }
            base.WndProc(ref message);
        }
    }

    sealed class PaneHint : Form {
        const int ToolWindow = 0x00000080;
        const int NoActivate = 0x08000000;

        public PaneHint() {
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.Manual;
            ShowInTaskbar = false;
            AutoScaleMode = AutoScaleMode.None;
            Font = ChromeFont;
            DoubleBuffered = true;
        }

        protected override bool ShowWithoutActivation { get { return true; } }

        protected override CreateParams CreateParams {
            get {
                var parameters = base.CreateParams;
                parameters.ExStyle |= ToolWindow | NoActivate;
                return parameters;
            }
        }
    }

    sealed class CaptionButton : Button {
        readonly string action;
        Color hoverColor, pressedColor;

        public bool Restore { get; set; }
        public bool Expanded { get; set; }
        protected override bool ShowFocusCues { get { return false; } }

        public CaptionButton(string action) {
            this.action = action;
            FlatStyle = FlatStyle.Flat;
            FlatAppearance.BorderSize = 0;
            UseVisualStyleBackColor = false;
            TabStop = false;
            AccessibleRole = AccessibleRole.PushButton;
        }

        public void ApplyColors(PanelPalette colors) {
            BackColor = colors.Sidebar;
            ForeColor = colors.Text;
            hoverColor = action == "close" ? Color.FromArgb(179, 46, 58) : colors.Hover;
            pressedColor = action == "close" ? Color.FromArgb(146, 35, 47) : colors.Line;
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs args) {
            bool hovered = Enabled && ClientRectangle.Contains(PointToClient(MousePosition));
            bool pressed = hovered && Capture && (MouseButtons & MouseButtons.Left) != 0;
            PaintFace(args.Graphics, hovered, pressed);
            var center = new Point(Width / 2, Height / 2);
            int half = Math.Max(4, Height / 8);
            bool closeHover = action == "close" && hovered;
            using (var pen = new Pen(closeHover ? Color.White : ForeColor, Math.Max(1F, Height / 30F))) {
                if (action == "sidebar") {
                    float scale = Height / 34f;
                    pen.Width = 1.275f * scale;
                    args.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
                    args.Graphics.DrawRectangle(pen, center.X - 6.75f * scale, center.Y - 5.25f * scale, 13.5f * scale, 10.5f * scale);
                    args.Graphics.DrawLine(pen, center.X - 2.25f * scale, center.Y - 5.25f * scale, center.X - 2.25f * scale, center.Y + 5.25f * scale);
                    if (Expanded) {
                        using (var fill = new SolidBrush(pen.Color))
                            args.Graphics.FillRectangle(fill, center.X - 5.25f * scale, center.Y - 3.75f * scale, 1.5f * scale, 7.5f * scale);
                    }
                } else if (action == "minimize") args.Graphics.DrawLine(pen, center.X - half, center.Y, center.X + half, center.Y);
                else if (action == "close") {
                    args.Graphics.DrawLine(pen, center.X - half, center.Y - half, center.X + half, center.Y + half);
                    args.Graphics.DrawLine(pen, center.X - half, center.Y + half, center.X + half, center.Y - half);
                } else if (Restore) {
                    int step = Math.Max(2, half / 2);
                    args.Graphics.DrawLines(pen, new[] {new Point(center.X - half + step, center.Y - half + step),
                        new Point(center.X - half + step, center.Y - half), new Point(center.X + half, center.Y - half),
                        new Point(center.X + half, center.Y + half - step), new Point(center.X + half - step, center.Y + half - step)});
                    args.Graphics.DrawRectangle(pen, center.X - half, center.Y - half + step, 2 * half - step, 2 * half - step);
                } else args.Graphics.DrawRectangle(pen, center.X - half, center.Y - half, 2 * half, 2 * half);
            }
        }

        void PaintFace(Graphics graphics, bool hovered, bool pressed) {
            var fill = pressed ? pressedColor : hovered ? hoverColor : BackColor;
            if (action != "sidebar" || !hovered) { graphics.Clear(fill); return; }
            graphics.Clear(BackColor);
            int inset = Math.Max(1, (int)Math.Round(4 * Height / 34.0));
            int radius = Math.Max(1, (int)Math.Round(8 * Height / 34.0));
            FillRound(graphics, Rectangle.Inflate(ClientRectangle, -inset, -inset), fill, radius);
        }

        protected override void OnMouseEnter(EventArgs args) { base.OnMouseEnter(args); Invalidate(); }
        protected override void OnMouseLeave(EventArgs args) { base.OnMouseLeave(args); Invalidate(); }
        protected override void OnMouseDown(MouseEventArgs args) { base.OnMouseDown(args); Invalidate(); }
        protected override void OnMouseUp(MouseEventArgs args) { base.OnMouseUp(args); Invalidate(); }
        protected override void OnMouseCaptureChanged(EventArgs args) { base.OnMouseCaptureChanged(args); Invalidate(); }
    }

    void InitializeWindowChrome() {
        sidebarWindow = new CaptionButton("sidebar");
        AttachPaneHint(sidebarWindow);
        paneHintDelay.Tick += (sender, args) => {
            paneHintDelay.Stop();
            var anchor = paneHintAnchor;
            if (anchor != null && anchor.Visible && anchor.ClientRectangle.Contains(anchor.PointToClient(MousePosition)))
                ShowPaneHint(anchor);
        };
        paneHint.Paint += (sender, args) => {
            FillRound(args.Graphics, paneHint.ClientRectangle, palette.Surface, ChromeSize(8), palette.Line);
            TextRenderer.DrawText(args.Graphics, paneHint.Text, paneHint.Font, paneHint.ClientRectangle, palette.Text,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix);
        };
        Deactivate += (sender, args) => HidePaneHint();
        VisibleChanged += (sender, args) => { if (!Visible) HidePaneHint(); };
        sidebarWindow.Click += (sender, args) => {
            sidebarExpanded = !sidebarExpanded;
            SyncSidebarChrome();
        };
        minimizeWindow = new CaptionButton("minimize") { AccessibleName = "最小化" };
        maximizeWindow = new CaptionButton("maximize") { AccessibleName = "最大化" };
        closeWindow = new CaptionButton("close") { AccessibleName = "关闭到托盘" };
        minimizeWindow.Click += (sender, args) => WindowState = FormWindowState.Minimized;
        maximizeWindow.Click += (sender, args) => WindowState = WindowState == FormWindowState.Maximized ? FormWindowState.Normal : FormWindowState.Maximized;
        closeWindow.Click += (sender, args) => Close();
        captionTips.SetToolTip(minimizeWindow, "最小化");
        captionTips.SetToolTip(closeWindow, "关闭到托盘");
        Controls.AddRange(new Control[] {sidebarWindow, minimizeWindow, maximizeWindow, closeWindow});
        resizeSurface = new ResizeSurface(this);
        Controls.Add(resizeSurface);
        resizeSurface.BringToFront();
        Disposed += (sender, args) => { captionTips.Dispose(); paneHintDelay.Dispose(); paneHint.Dispose(); };
        LayoutWindowChrome();
        ApplyWindowChromeColors();
        SyncSidebarChrome();
    }

    void SyncSidebarChrome() {
        if (paneHintAnchor == sidebarWindow) HidePaneHint();
        sidebarWindow.Visible = workbench;
        sidebarWindow.Expanded = sidebarExpanded;
        string label = sidebarExpanded ? "收起历史会话栏" : "打开历史会话栏";
        sidebarWindow.AccessibleName = label;
        sidebarWindow.Invalidate();
        if (workbench && chat.CoreWebView2 != null)
            chat.CoreWebView2.PostWebMessageAsJson(Json.Serialize(new { type = "sidebar-visibility", expanded = sidebarExpanded }));
    }

    void AttachPaneHint(Button button) {
        button.MouseEnter += (sender, args) => {
            HidePaneHint();
            paneHintAnchor = button;
            paneHintDelay.Start();
        };
        EventHandler hide = (sender, args) => { if (paneHintAnchor == button) HidePaneHint(); };
        button.MouseLeave += hide;
        button.MouseDown += (sender, args) => hide(sender, args);
        button.VisibleChanged += hide;
        button.Disposed += hide;
    }

    void ShowPaneHint(Button button) {
        paneHintAnchor = button;
        paneHint.Text = button.AccessibleName;
        var textSize = TextRenderer.MeasureText(paneHint.Text, paneHint.Font);
        int width = textSize.Width + ChromeSize(16);
        var anchor = RectangleToClient(button.RectangleToScreen(button.ClientRectangle));
        int left = button == sidebarWindow ? ChromeSize(8) : anchor.Right - width;
        var location = PointToScreen(new Point(left, anchor.Bottom + ChromeSize(4)));
        paneHint.Bounds = new Rectangle(location, new Size(width, textSize.Height + ChromeSize(8)));
        using (var shape = RoundedPath(new Rectangle(0, 0, paneHint.Width + 1, paneHint.Height + 1), ChromeSize(8)))
            paneHint.Region = new Region(shape);
        if (!paneHint.Visible) paneHint.Show(this);
        paneHint.Invalidate();
    }

    void HidePaneHint() {
        paneHintAnchor = null;
        paneHintDelay.Stop();
        paneHint.Hide();
    }

    void ApplyWindowChromeColors() {
        BackColor = palette.Sidebar;
        split.Panel1.BackColor = palette.Sidebar;
        paneHint.BackColor = palette.Surface;
        paneHint.Invalidate();
        sidebarWindow.ApplyColors(palette);
        minimizeWindow.ApplyColors(palette);
        maximizeWindow.ApplyColors(palette);
        closeWindow.ApplyColors(palette);
        chat.DefaultBackgroundColor = palette.Sidebar;
        Invalidate();
    }

    int WindowDpi() {
        uint dpi = 96;
        if (IsHandleCreated) {
            try { dpi = GetDpiForWindow(Handle); } catch (EntryPointNotFoundException) { }
        }
        return (int)(dpi == 0 ? 96 : dpi);
    }

    int ChromeSize(int logical) { return (logical * WindowDpi() + 48) / 96; }

    int RightResizeGrip { get { return WindowState == FormWindowState.Maximized ? 0 : ChromeSize(4); } }

    void UpdateRightResizeGutter() {
        int grip = RightResizeGrip;
        var chatPadding = new Padding(0, 0, split.Panel2Collapsed ? grip : 0, 0);
        if (split.Panel1.Padding != chatPadding) split.Panel1.Padding = chatPadding;
        var framePadding = new Padding(1, Math.Max(1, WindowDpi() / 96), Math.Max(1, grip), 1);
        if (rightFrame.Padding != framePadding) rightFrame.Padding = framePadding;
    }

    void LayoutWindowChrome() {
        if (closeWindow == null) return;
        HidePaneHint();
        bool maximized = WindowState == FormWindowState.Maximized;
        int edge = maximized ? 0 : ChromeSize(6);
        int titleHeight = ChromeSize(34);
        int buttonWidth = ChromeSize(44);
        sidebarWindow.SetBounds(0, 0, buttonWidth, titleHeight);
        Padding = new Padding(0, titleHeight, 0, 0);
        UpdateRightResizeGutter();
        int stripHeight = ChromeSize(WorkspaceHeaderHeight);
        foreach (var pane in panes.Values) pane.Tabs.SetStripHeight(stripHeight);
        if (resizeSurface != null) resizeSurface.LayoutEdges(edge, Padding.Top, RightResizeGrip);
        closeWindow.SetBounds(ClientSize.Width - buttonWidth, 0, buttonWidth, titleHeight);
        maximizeWindow.SetBounds(closeWindow.Left - buttonWidth, 0, buttonWidth, titleHeight);
        minimizeWindow.SetBounds(maximizeWindow.Left - buttonWidth, 0, buttonWidth, titleHeight);
        if (maximizeWindow.Restore != maximized || captionTips.GetToolTip(maximizeWindow).Length == 0) {
            if (IsHandleCreated) ApplyCornerPreference(Handle, maximized);
            maximizeWindow.Restore = maximized;
            maximizeWindow.AccessibleName = maximized ? "还原" : "最大化";
            captionTips.SetToolTip(maximizeWindow, maximizeWindow.AccessibleName);
            maximizeWindow.Invalidate();
        }
        Invalidate();
    }

    static void ApplyCornerPreference(IntPtr window, bool maximized) {
        uint corners = maximized ? DwmSquareCorners : DwmRoundCorners;
        DwmSetWindowAttribute(window, DwmCornerPreferenceAttribute, ref corners, sizeof(uint));
    }

    void ApplyWindowEffects(IntPtr window) {
        ApplyCornerPreference(window, WindowState == FormWindowState.Maximized);
        uint border = DwmNoBorderColor;
        DwmSetWindowAttribute(window, DwmBorderColorAttribute, ref border, sizeof(uint));
        uint policy = DwmNcRenderingDisabled;
        DwmSetWindowAttribute(window, DwmNcRenderingPolicyAttribute, ref policy, sizeof(uint));
    }

    protected override void OnHandleCreated(EventArgs args) {
        base.OnHandleCreated(args);
        ApplyWindowEffects(Handle);
        LayoutWindowChrome();
    }

    protected override void OnResize(EventArgs args) {
        base.OnResize(args);
        LayoutWindowChrome();
    }

    static int ChromeHitTest(Point position, Size size, Padding inset, int resizeBorder, int rightGrip) {
        if (resizeBorder > 0) {
            bool left = position.X < resizeBorder, right = position.X >= size.Width - resizeBorder;
            if (position.Y < resizeBorder) return left ? TopLeftHit : right ? TopRightHit : TopHit;
            if (position.Y >= size.Height - resizeBorder) return left ? BottomLeftHit : right ? BottomRightHit : BottomHit;
            if (left) return LeftHit;
            if (right && (position.Y < inset.Top || position.X >= size.Width - rightGrip)) return RightHit;
        }
        return position.Y < inset.Top ? CaptionHit : ClientHit;
    }

    protected override void WndProc(ref Message message) {
        if (message.Msg == NonClientPaint) {
            message.Result = IntPtr.Zero;
            return;
        }
        if (message.Msg == NonClientActivate) message.LParam = new IntPtr(-1);
        if (message.Msg == GetMinMaxInfoMessage && message.LParam != IntPtr.Zero) {
            base.WndProc(ref message);
            var limits = (MinMaxInfo)Marshal.PtrToStructure(message.LParam, typeof(MinMaxInfo));
            var monitor = Screen.FromHandle(message.HWnd);
            var area = monitor.WorkingArea;
            limits.MaxPosition = new Point(area.Left - monitor.Bounds.Left, area.Top - monitor.Bounds.Top);
            limits.MaxSize = new Point(area.Width, area.Height);
            Marshal.StructureToPtr(limits, message.LParam, false);
            return;
        }
        if (message.Msg == WindowPositionChangedMessage) {
            bool previous = calculatingClientBounds;
            calculatingClientBounds = true;
            try { base.WndProc(ref message); }
            finally { calculatingClientBounds = previous; }
            return;
        }
        if (message.Msg == NonClientCalcSize && message.LParam != IntPtr.Zero) {
            message.Result = IntPtr.Zero;
            return;
        }
        if (message.Msg == NonClientHitTest && closeWindow != null) {
            long coordinates = message.LParam.ToInt64();
            var position = PointToClient(new Point(unchecked((short)coordinates), unchecked((short)(coordinates >> 16))));
            int hit = ChromeHitTest(position, ClientSize, Padding, WindowState == FormWindowState.Maximized ? 0 : ChromeSize(6), RightResizeGrip);
            if (hit == CaptionHit && ((sidebarWindow.Visible && sidebarWindow.Bounds.Contains(position)) || minimizeWindow.Bounds.Contains(position) || maximizeWindow.Bounds.Contains(position) || closeWindow.Bounds.Contains(position))) hit = ClientHit;
            message.Result = (IntPtr)hit;
            return;
        }
        base.WndProc(ref message);
        if (message.Msg == DwmCompositionChangedMessage) ApplyWindowEffects(message.HWnd);
        if (message.Msg == DpiChangedMessage) {
            LayoutWindowChrome();
            RefreshPane(false);
        }
    }
}
