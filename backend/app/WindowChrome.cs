using System;
using System.Drawing;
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
    static readonly Font WindowTitleFont = new Font("Segoe UI", 9F, FontStyle.Bold);
    static readonly Font WindowMarkFont = new Font("Segoe UI", 8F, FontStyle.Bold);
    CaptionButton minimizeWindow, maximizeWindow, closeWindow;
    ResizeSurface resizeSurface;
    bool calculatingClientBounds;
    readonly ToolTip captionTips = new ToolTip();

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
        public void LayoutEdges(int edge, int titleHeight) {
            Visible = edge > 0;
            if (edge == 0) return;
            Bounds = owner.ClientRectangle;
            var frame = new Region(ClientRectangle);
            frame.Exclude(new Rectangle(edge, edge, Math.Max(0, Width - 2 * edge), Math.Max(0, Height - 2 * edge)));
            frame.Exclude(new Rectangle(0, 0, Math.Max(0, Width - edge), titleHeight));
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

    sealed class CaptionButton : Button {
        readonly string action;
        Color hoverColor, pressedColor;

        public bool Restore { get; set; }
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
            args.Graphics.Clear(pressed ? pressedColor : hovered ? hoverColor : BackColor);
            var center = new Point(Width / 2, Height / 2);
            int half = Math.Max(4, Height / 8);
            bool closeHover = action == "close" && hovered;
            using (var pen = new Pen(closeHover ? Color.White : ForeColor, Math.Max(1F, Height / 30F))) {
                if (action == "minimize") args.Graphics.DrawLine(pen, center.X - half, center.Y, center.X + half, center.Y);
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

        protected override void OnMouseEnter(EventArgs args) { base.OnMouseEnter(args); Invalidate(); }
        protected override void OnMouseLeave(EventArgs args) { base.OnMouseLeave(args); Invalidate(); }
        protected override void OnMouseDown(MouseEventArgs args) { base.OnMouseDown(args); Invalidate(); }
        protected override void OnMouseUp(MouseEventArgs args) { base.OnMouseUp(args); Invalidate(); }
        protected override void OnMouseCaptureChanged(EventArgs args) { base.OnMouseCaptureChanged(args); Invalidate(); }
    }

    void InitializeWindowChrome() {
        minimizeWindow = new CaptionButton("minimize") { AccessibleName = "最小化" };
        maximizeWindow = new CaptionButton("maximize") { AccessibleName = "最大化" };
        closeWindow = new CaptionButton("close") { AccessibleName = "关闭" };
        minimizeWindow.Click += (sender, args) => WindowState = FormWindowState.Minimized;
        maximizeWindow.Click += (sender, args) => WindowState = WindowState == FormWindowState.Maximized ? FormWindowState.Normal : FormWindowState.Maximized;
        closeWindow.Click += (sender, args) => Close();
        captionTips.SetToolTip(minimizeWindow, "最小化");
        captionTips.SetToolTip(closeWindow, "关闭");
        Controls.AddRange(new Control[] {minimizeWindow, maximizeWindow, closeWindow});
        resizeSurface = new ResizeSurface(this);
        Controls.Add(resizeSurface);
        resizeSurface.BringToFront();
        Disposed += (sender, args) => captionTips.Dispose();
        LayoutWindowChrome();
        ApplyWindowChromeColors();
    }

    void ApplyWindowChromeColors() {
        BackColor = palette.Canvas;
        minimizeWindow.ApplyColors(palette);
        maximizeWindow.ApplyColors(palette);
        closeWindow.ApplyColors(palette);
        chat.DefaultBackgroundColor = palette.Canvas;
        Invalidate();
    }

    int ChromeSize(int logical) {
        uint dpi = 96;
        if (IsHandleCreated) {
            try { dpi = GetDpiForWindow(Handle); } catch (EntryPointNotFoundException) { }
        }
        return (logical * (int)(dpi == 0 ? 96 : dpi) + 48) / 96;
    }

    void LayoutWindowChrome() {
        if (closeWindow == null) return;
        bool maximized = WindowState == FormWindowState.Maximized;
        int edge = maximized ? 0 : ChromeSize(6);
        int titleHeight = ChromeSize(34);
        int buttonWidth = ChromeSize(44);
        Padding = new Padding(0, titleHeight, 0, 0);
        if (resizeSurface != null) resizeSurface.LayoutEdges(edge, Padding.Top);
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

    protected override void OnPaint(PaintEventArgs args) {
        base.OnPaint(args);
        if (closeWindow == null || ClientSize.Width < 2 || ClientSize.Height < 2) return;
        using (var strip = new SolidBrush(palette.Sidebar))
        using (var line = new Pen(palette.Line)) {
            args.Graphics.FillRectangle(strip, 0, 0, ClientSize.Width, Padding.Top);
            args.Graphics.DrawLine(line, 0, Padding.Top - 1, ClientSize.Width, Padding.Top - 1);
        }
        int markSize = ChromeSize(22);
        var badge = new Rectangle(Padding.Left + ChromeSize(9), closeWindow.Top + (closeWindow.Height - markSize) / 2, markSize, markSize);
        FillRound(args.Graphics, badge, palette.Primary, ChromeSize(5));
        var center = TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPadding;
        TextRenderer.DrawText(args.Graphics, "TA", WindowMarkFont, badge, palette.PrimaryText, center);
        int titleLeft = badge.Right + ChromeSize(8);
        var title = new Rectangle(titleLeft, closeWindow.Top, Math.Max(0, minimizeWindow.Left - titleLeft - ChromeSize(8)), closeWindow.Height);
        TextRenderer.DrawText(args.Graphics, Text, WindowTitleFont, title, palette.Text,
            TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
    }

    static int ChromeHitTest(Point position, Size size, Padding inset, int resizeBorder) {
        if (resizeBorder > 0) {
            bool left = position.X < resizeBorder, right = position.X >= size.Width - resizeBorder;
            if (position.Y < resizeBorder) return left ? TopLeftHit : right ? TopRightHit : TopHit;
            if (position.Y >= size.Height - resizeBorder) return left ? BottomLeftHit : right ? BottomRightHit : BottomHit;
            if (left) return LeftHit;
            if (right) return RightHit;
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
            int hit = ChromeHitTest(position, ClientSize, Padding, WindowState == FormWindowState.Maximized ? 0 : ChromeSize(6));
            if (hit == CaptionHit && (minimizeWindow.Bounds.Contains(position) || maximizeWindow.Bounds.Contains(position) || closeWindow.Bounds.Contains(position))) hit = ClientHit;
            message.Result = (IntPtr)hit;
            return;
        }
        base.WndProc(ref message);
        if (message.Msg == DwmCompositionChangedMessage) ApplyWindowEffects(message.HWnd);
        if (message.Msg == DpiChangedMessage) LayoutWindowChrome();
    }
}
