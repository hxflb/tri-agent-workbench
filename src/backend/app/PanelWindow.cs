using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

partial class PanelWindow : Form {
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 24000000 };
    static readonly Font ChromeFont = new Font("Segoe UI", 9F);
    static readonly Font HeadingFont = new Font("Segoe UI", 13F, FontStyle.Bold);
    const int TabLimit = 20;
    readonly SplitContainer split = new SplitContainer { Dock = DockStyle.Fill };
    readonly WebView2 chat = new WebView2 { Dock = DockStyle.Fill };
    readonly Dictionary<string, Pane> panes = new Dictionary<string, Pane>();
    readonly SemaphoreSlim operations = new SemaphoreSlim(1);
    readonly string profile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "TriAgentWorkbench", "panel-data");
    readonly string entry;
    Task<CoreWebView2Environment> environment;
    string selected = "";
    string draftWorkspace = "";
    bool workbench = true;
    int panelWidth = 600;
    PanelPalette palette = new PanelPalette(false);

    sealed class PanelPalette {
        public readonly Color Canvas, Sidebar, Surface, Subtle, Hover, Text, Soft, Line, Accent, Primary, PrimaryText;

        public PanelPalette(bool dark) {
            Canvas = ColorTranslator.FromHtml(dark ? "#141e24" : "#f8fafb");
            Sidebar = ColorTranslator.FromHtml(dark ? "#10191e" : "#eef3f4");
            Surface = ColorTranslator.FromHtml(dark ? "#1c292f" : "#ffffff");
            Subtle = ColorTranslator.FromHtml(dark ? "#223138" : "#f2f6f7");
            Hover = ColorTranslator.FromHtml(dark ? "#2c4149" : "#e1ebed");
            Text = ColorTranslator.FromHtml(dark ? "#e4eef0" : "#1b3039");
            Soft = ColorTranslator.FromHtml(dark ? "#b1c6cc" : "#47606c");
            Line = ColorTranslator.FromHtml(dark ? "#32444c" : "#d6e2e5");
            Accent = ColorTranslator.FromHtml(dark ? "#84d7d7" : "#096977");
            Primary = ColorTranslator.FromHtml(dark ? "#9adedd" : "#135e6b");
            PrimaryText = ColorTranslator.FromHtml(dark ? "#102e34" : "#ffffff");
        }
    }

    static void FillRound(Graphics graphics, Rectangle bounds, Color color, int radius, Color? border = null) {
        if (bounds.Width < 2 || bounds.Height < 2) return;
        int diameter = Math.Min(radius * 2, Math.Min(bounds.Width - 1, bounds.Height - 1));
        using (var path = new GraphicsPath())
        using (var brush = new SolidBrush(color)) {
            path.AddArc(bounds.Left, bounds.Top, diameter, diameter, 180, 90);
            path.AddArc(bounds.Right - diameter - 1, bounds.Top, diameter, diameter, 270, 90);
            path.AddArc(bounds.Right - diameter - 1, bounds.Bottom - diameter - 1, diameter, diameter, 0, 90);
            path.AddArc(bounds.Left, bounds.Bottom - diameter - 1, diameter, diameter, 90, 90);
            path.CloseFigure();
            var oldMode = graphics.SmoothingMode;
            graphics.SmoothingMode = SmoothingMode.AntiAlias;
            graphics.FillPath(brush, path);
            if (border.HasValue) {
                using (var pen = new Pen(border.Value)) graphics.DrawPath(pen, path);
            }
            graphics.SmoothingMode = oldMode;
        }
    }

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern IntPtr SendMessage(IntPtr window, int message, IntPtr wParam, string text);
    const int SetCueBanner = 0x1501;

    static TextBox AddressBox(string label, string hint = null) {
        var address = new TextBox { BorderStyle = BorderStyle.None, Dock = DockStyle.Fill, AccessibleName = label };
        if (hint != null) address.HandleCreated += (sender, args) => SendMessage(address.Handle, SetCueBanner, new IntPtr(1), hint);
        return address;
    }

    static Panel AddressField(TextBox address, bool rounded = false) {
        var field = new Panel { Dock = DockStyle.Fill, Margin = new Padding(4, 4, 6, 4), Padding = new Padding(9, 6, 9, 4), Tag = rounded ? "launcher-field" : "field" };
        field.Controls.Add(address);
        field.Paint += (sender, args) => {
            var bounds = field.ClientRectangle;
            var border = address.Focused && address.Tag is Color ? (Color)address.Tag : field.ForeColor;
            if (rounded) FillRound(args.Graphics, bounds, address.BackColor, 9, border);
            else using (var pen = new Pen(border))
                if (bounds.Width > 1 && bounds.Height > 1) args.Graphics.DrawRectangle(pen, 0, 0, bounds.Width - 1, bounds.Height - 1);
        };
        address.GotFocus += (sender, args) => field.Invalidate();
        address.LostFocus += (sender, args) => field.Invalidate();
        return field;
    }

    sealed class LauncherCard : TableLayoutPanel {
        public PanelPalette Colors;

        protected override void OnPaintBackground(PaintEventArgs args) {
            if (Colors == null) { base.OnPaintBackground(args); return; }
            args.Graphics.Clear(Colors.Canvas);
            FillRound(args.Graphics, ClientRectangle, Colors.Subtle, 16, Colors.Line);
        }
    }

    sealed class LauncherButton : Button {
        public PanelPalette Colors;

        public LauncherButton() {
            SetStyle(ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
        }

        protected override void OnPaint(PaintEventArgs args) {
            if (Colors == null) { base.OnPaint(args); return; }
            bool primary = (string)Tag == "primary";
            bool hovered = Enabled && ClientRectangle.Contains(PointToClient(MousePosition));
            var fill = !Enabled ? Colors.Subtle : hovered ? (primary ? Colors.Soft : Colors.Hover)
                : primary ? Colors.Primary : Colors.Surface;
            Color? border = Focused && ShowFocusCues ? Colors.Accent : primary && Enabled ? (Color?)null : Colors.Line;
            args.Graphics.Clear(Colors.Subtle);
            FillRound(args.Graphics, ClientRectangle, fill, 9, border);
            TextRenderer.DrawText(args.Graphics, Text, Font, ClientRectangle,
                !Enabled ? Colors.Soft : primary ? Colors.PrimaryText : Colors.Text,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix);
        }

        protected override void OnMouseEnter(EventArgs args) { base.OnMouseEnter(args); Invalidate(); }
        protected override void OnMouseLeave(EventArgs args) { base.OnMouseLeave(args); Invalidate(); }
    }

    sealed class BrowserButton : Button {
        readonly string icon;
        public PanelPalette Colors;

        public BrowserButton(string icon, string label) {
            this.icon = icon;
            AccessibleName = label;
            Dock = DockStyle.Fill;
            Margin = new Padding(1, 2, 1, 2);
            Cursor = Cursors.Hand;
            var tip = new ToolTip();
            tip.SetToolTip(this, label);
            Disposed += (sender, args) => tip.Dispose();
            SetStyle(ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
        }

        protected override void OnPaint(PaintEventArgs args) {
            if (Colors == null) { base.OnPaint(args); return; }
            var graphics = args.Graphics;
            graphics.Clear(Colors.Sidebar);
            bool hovered = Enabled && ClientRectangle.Contains(PointToClient(MousePosition));
            bool collapse = icon == "collapse";
            Color? border = Focused && ShowFocusCues ? Colors.Accent : collapse ? Colors.Line : (Color?)null;
            if (collapse || hovered || border.HasValue)
                FillRound(graphics, ClientRectangle, hovered ? Colors.Hover : collapse ? Colors.Subtle : Colors.Sidebar, 6, border);
            graphics.SmoothingMode = SmoothingMode.AntiAlias;
            float centerX = Width / 2f, centerY = Height / 2f;
            using (var pen = new Pen(Enabled ? Colors.Text : Colors.Soft, 1.5f) { StartCap = LineCap.Round, EndCap = LineCap.Round, LineJoin = LineJoin.Round }) {
                if (collapse) {
                    graphics.DrawRectangle(pen, centerX - 7, centerY - 5, 14, 10);
                    graphics.DrawLine(pen, centerX + 3, centerY - 5, centerX + 3, centerY + 5);
                    graphics.DrawLines(pen, new[] { new PointF(centerX - 3, centerY - 2), new PointF(centerX - 1, centerY), new PointF(centerX - 3, centerY + 2) });
                } else if (icon == "reload") {
                    if (Text == "stop") graphics.DrawRectangle(pen, centerX - 4, centerY - 4, 8, 8);
                    else {
                        graphics.DrawArc(pen, centerX - 5, centerY - 5, 10, 10, -45, 300);
                        graphics.DrawLines(pen, new[] {new PointF(centerX + 1, centerY - 1), new PointF(centerX + 5, centerY - 1), new PointF(centerX + 5, centerY - 5)});
                    }
                } else {
                    int direction = icon == "back" ? -1 : 1;
                    graphics.DrawLine(pen, centerX - 5, centerY, centerX + 5, centerY);
                    graphics.DrawLines(pen, new[] {new PointF(centerX + direction, centerY - 4), new PointF(centerX + direction * 5, centerY), new PointF(centerX + direction, centerY + 4)});
                }
            }
        }

        protected override void OnMouseEnter(EventArgs args) { base.OnMouseEnter(args); Invalidate(); }
        protected override void OnMouseLeave(EventArgs args) { base.OnMouseLeave(args); Invalidate(); }
    }

    static void StyleChrome(Control control, PanelPalette colors) {
        var tabs = control as PanelTabs;
        if (tabs != null) tabs.Colors = colors;
        var launcher = control as LauncherCard;
        if (launcher != null) launcher.Colors = colors;
        var launcherButton = control as LauncherButton;
        if (launcherButton != null) launcherButton.Colors = colors;
        var browserButton = control as BrowserButton;
        if (browserButton != null) browserButton.Colors = colors;
        var view = control as WebView2;
        if (view != null) { view.DefaultBackgroundColor = colors.Canvas; return; }
        string tone = control.Tag as string;
        control.BackColor = tone == "strip" || tabs != null ? colors.Sidebar
            : tone == "field" || control is TextBox ? colors.Surface
            : tone == "launcher" || tone == "launcher-hint" || tone == "launcher-field" ? colors.Subtle : colors.Canvas;
        control.ForeColor = tone == "secondary" || tone == "launcher-hint" ? colors.Soft
            : tone == "field" || tone == "launcher-field" ? colors.Line : colors.Text;
        var button = control as Button;
        if (button != null) {
            button.BackColor = tone == "primary" ? colors.Primary : colors.Sidebar;
            button.ForeColor = tone == "primary" ? colors.PrimaryText : colors.Text;
            button.FlatAppearance.MouseOverBackColor = tone == "primary" ? colors.Soft : colors.Hover;
            button.FlatAppearance.MouseDownBackColor = tone == "primary" ? colors.Soft : colors.Hover;
            button.FlatAppearance.BorderColor = colors.Line;
        }
        if (control is TextBox) control.Tag = colors.Accent;
        foreach (Control child in control.Controls) StyleChrome(child, colors);
        control.Invalidate();
    }

    class Page : Panel {
        public readonly string Id = Guid.NewGuid().ToString("N");
        public string ToolTipText { get; set; }
        public string Kind { get; private set; }
        public WebView2 View { get; private set; }
        public TextBox Address { get; private set; }
        public Button Back { get; private set; }
        public Button Forward { get; private set; }
        public Button Reload { get; private set; }
        public Button OpenTerminal { get; private set; }
        public string PendingAction;
        public BrowserDiagnostics Diagnostics { get; private set; }
        public bool Loaded;
        public bool Busy;
        public string Armed, FaultMode, FaultPath, FaultOrigin;
        public string EmulatedTheme, EmulatedMotion;
        public bool ReviewRequired;
        public string FillRef, FillUrl, FillScope;
        public ulong FillNavigation;
        public string ClickApproval, ReviewUrl, ReviewTarget, ReviewField, ReviewExpected, ReviewScope;
        public ulong ReviewNavigation;
        public DateTime ReviewDeadline;
        public DateTime ArmedUntil;
        public object Outcome;
        public ulong NavigationId;
        public CoreWebView2 Core { get { return View == null ? null : View.CoreWebView2; } }

        public void SetContent(string kind, string name) {
            foreach (Control control in Controls.Cast<Control>().ToArray()) control.Dispose();
            Kind = kind;
            Text = name == null ? "新标签页" : Path.GetFileName(name);
            ToolTipText = name ?? "新标签页";
            View = null;
            Address = null;
            Back = Forward = Reload = null;
            OpenTerminal = null;
            PendingAction = null;
            Diagnostics = null;
            Loaded = Busy = false;
            NavigationId = 0;
            if (kind != "editor" && kind != "new" && kind != "terminal") {
                View = new WebView2 { Dock = DockStyle.Fill, Visible = kind != "web" };
                if (kind != "web") Controls.Add(View);
            }
            if (kind == "web") {
                Diagnostics = new BrowserDiagnostics();
                Address = AddressBox("网页地址");
                Back = new BrowserButton("back", "后退");
                Forward = new BrowserButton("forward", "前进");
                Reload = new BrowserButton("reload", "刷新或停止");
                var layout = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 2, Margin = Padding.Empty };
                layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
                layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 42));
                layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
                var bar = new TableLayoutPanel { Dock = DockStyle.Fill, Margin = Padding.Empty, Padding = new Padding(5, 4, 5, 4), ColumnCount = 4, RowCount = 1, Tag = "strip" };
                bar.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
                foreach (var width in new[] { 30, 30, 30, 0 })
                    bar.ColumnStyles.Add(new ColumnStyle(width == 0 ? SizeType.Percent : SizeType.Absolute, width == 0 ? 100 : width));
                var field = AddressField(Address, true);
                field.Tag = "field";
                field.Margin = new Padding(4, 2, 4, 2);
                var controls = new Control[] { Back, Forward, Reload, field };
                for (var index = 0; index < controls.Length; index++) bar.Controls.Add(controls[index], index, 0);
                layout.Controls.Add(bar, 0, 0);
                View.Margin = Padding.Empty;
                layout.Controls.Add(View, 0, 1);
                Controls.Add(layout);
            }
            if (kind == "new") {
                Address = AddressBox("网址或本机文件路径", "输入域名或文件路径，按回车打开");
                OpenTerminal = ButtonFor("›_  打开终端", "打开新 PowerShell 终端", true);
                var stage = new Panel { Dock = DockStyle.Fill, AutoScroll = true };
                var launcher = new LauncherCard { Height = 114, Padding = new Padding(16), ColumnCount = 1, RowCount = 2, Tag = "launcher" };
                launcher.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
                launcher.RowStyles.Add(new RowStyle(SizeType.Absolute, 40));
                launcher.RowStyles.Add(new RowStyle(SizeType.Absolute, 42));
                launcher.Controls.Add(AddressField(Address, true), 0, 0);
                launcher.Controls.Add(OpenTerminal, 0, 1);
                stage.Controls.Add(launcher);
                stage.AutoScrollMinSize = new Size(0, launcher.Height + 24);
                Action center = () => {
                    int width = Math.Min(456, Math.Max(1, stage.ClientSize.Width - 24));
                    int left = Math.Max(0, (stage.ClientSize.Width - width) / 2);
                    int top = Math.Max(12, (stage.ClientSize.Height - launcher.Height) / 2);
                    launcher.SetBounds(left + stage.AutoScrollPosition.X, top + stage.AutoScrollPosition.Y, width, launcher.Height);
                };
                stage.ClientSizeChanged += (sender, args) => center();
                Controls.Add(stage);
                center();
            }
        }
    }

    sealed class TerminalPane : TableLayoutPanel {
        const int HistoryLimit = 100000;
        readonly Process shell;
        readonly TextBox output;
        readonly TextBox input;
        readonly Button send;
        readonly System.Windows.Forms.Timer pump;
        readonly StringBuilder pending = new StringBuilder();
        StreamWriter commands;
        bool started;

        public TerminalPane(string workspace) {
            Dock = DockStyle.Fill;
            Padding = new Padding(10);
            ColumnCount = 2;
            RowCount = 3;
            ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 64));
            RowStyles.Add(new RowStyle(SizeType.Absolute, 30));
            RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            RowStyles.Add(new RowStyle(SizeType.Absolute, 38));
            var title = new Label { Text = "PowerShell · " + workspace, AutoEllipsis = true, Dock = DockStyle.Fill, Tag = "secondary" };
            output = new TextBox { ReadOnly = true, Multiline = true, ScrollBars = ScrollBars.Vertical, Dock = DockStyle.Fill, AccessibleName = "终端输出" };
            input = AddressBox("PowerShell 命令");
            send = ButtonFor("运行", "运行 PowerShell 命令");
            send.Tag = "primary";
            Controls.Add(title, 0, 0); SetColumnSpan(title, 2);
            Controls.Add(output, 0, 1); SetColumnSpan(output, 2);
            Controls.Add(AddressField(input), 0, 2);
            Controls.Add(send, 1, 2);

            var info = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "WindowsPowerShell", "v1.0", "powershell.exe"), "-NoLogo -NoProfile -NonInteractive -Command -") {
                WorkingDirectory = workspace, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
            };
            info.EnvironmentVariables.Remove("WORKBENCH_TOKEN");
            shell = new Process { StartInfo = info };
            shell.OutputDataReceived += (sender, args) => { if (args.Data != null) QueueLine(args.Data); };
            shell.ErrorDataReceived += (sender, args) => { if (args.Data != null) QueueLine(args.Data); };
            pump = new System.Windows.Forms.Timer { Interval = 100 };
            pump.Tick += (sender, args) => FlushOutput();
            send.Click += (sender, args) => Execute();
            input.KeyDown += (sender, args) => { if (args.KeyCode == Keys.Enter) { args.SuppressKeyPress = true; Execute(); } };
        }

        public void Start() {
            if (!shell.Start()) throw new IOException("无法启动 PowerShell。");
            started = true;
            commands = new StreamWriter(shell.StandardInput.BaseStream, new UTF8Encoding(false)) { AutoFlush = true };
            commands.WriteLine("[Console]::InputEncoding = [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); $OutputEncoding = [Console]::OutputEncoding");
            shell.BeginOutputReadLine();
            shell.BeginErrorReadLine();
            pump.Start();
            input.Focus();
        }

        void Execute() {
            string command = input.Text;
            if (String.IsNullOrWhiteSpace(command) || !started || shell.HasExited) return;
            QueueLine("PS> " + command);
            try { commands.WriteLine(command); input.Clear(); }
            catch (IOException) { QueueLine("无法写入终端，PowerShell 可能已退出。"); }
        }

        void QueueLine(string text) {
            lock (pending) {
                pending.AppendLine(text.Length > HistoryLimit ? text.Substring(text.Length - HistoryLimit) : text);
                if (pending.Length > HistoryLimit) pending.Remove(0, pending.Length - HistoryLimit);
            }
        }

        void FlushOutput() {
            string text;
            lock (pending) { text = pending.ToString(); pending.Clear(); }
            if (started && shell.HasExited && send.Enabled) {
                send.Enabled = input.Enabled = false;
                text += "PowerShell 已退出。" + Environment.NewLine;
            }
            if (text.Length == 0) return;
            if (output.TextLength + text.Length > HistoryLimit) {
                output.Select(0, Math.Min(output.TextLength, output.TextLength + text.Length - HistoryLimit));
                output.SelectedText = "";
            }
            output.AppendText(text);
        }

        protected override void Dispose(bool disposing) {
            if (disposing && !IsDisposed) {
                pump.Dispose();
                if (started) {
                    try { if (!shell.HasExited) shell.Kill(); } catch (InvalidOperationException) {} catch (System.ComponentModel.Win32Exception) {}
                    try { if (commands != null) commands.Dispose(); } catch (IOException) {}
                }
                shell.Dispose();
            }
            base.Dispose(disposing);
        }
    }

    sealed class TabMenuRenderer : ToolStripRenderer {
        readonly PanelPalette colors;

        public TabMenuRenderer(PanelPalette colors) { this.colors = colors; }

        protected override void OnRenderToolStripBackground(ToolStripRenderEventArgs args) {
            args.Graphics.Clear(colors.Surface);
            FillRound(args.Graphics, args.ToolStrip.ClientRectangle, colors.Surface, 11, colors.Line);
        }

        protected override void OnRenderMenuItemBackground(ToolStripItemRenderEventArgs args) {
            if (args.Item.Selected) FillRound(args.Graphics, new Rectangle(Point.Empty, args.Item.Size), colors.Hover, 8);
        }

        protected override void OnRenderItemText(ToolStripItemTextRenderEventArgs args) {
            var item = (ToolStripMenuItem)args.Item;
            var flags = TextFormatFlags.NoPrefix | TextFormatFlags.SingleLine | TextFormatFlags.VerticalCenter;
            var label = new Rectangle(10, 0, Math.Max(0, item.Width - 40), item.Height);
            TextRenderer.DrawText(args.Graphics, item.Text, item.Font, label, colors.Text, flags | TextFormatFlags.EndEllipsis);
            if (!item.Checked) return;
            int centerX = item.Width - 17, centerY = item.Height / 2;
            using (var pen = new Pen(colors.Accent, 1.6f) { StartCap = LineCap.Round, EndCap = LineCap.Round, LineJoin = LineJoin.Round })
                args.Graphics.DrawLines(pen, new[] { new Point(centerX - 4, centerY), new Point(centerX - 1, centerY + 3), new Point(centerX + 5, centerY - 3) });
        }
    }

    class PanelTabs : Panel {
        static readonly Font TabMenuSelectedFont = new Font(ChromeFont, FontStyle.Bold);
        readonly List<Page> pages = new List<Page>();
        readonly ToolTip toolTip = new ToolTip();
        readonly ContextMenuStrip overflow = new ContextMenuStrip { ShowImageMargin = false, ShowCheckMargin = false, Padding = new Padding(4) };
        Point hover = new Point(-1, -1);
        Rectangle addBounds, overflowBounds;
        Page selected;
        public readonly Button Collapse = new BrowserButton("collapse", "收起右侧面板") { Dock = DockStyle.None };
        public PanelPalette Colors = new PanelPalette(false);
        public event Action AddRequested;
        public event Action<Page> CloseRequested;
        public event EventHandler SelectedIndexChanged;
        public int PageCount { get { return pages.Count; } }
        public IList<Page> TabPages { get { return pages.AsReadOnly(); } }
        public Page SelectedTab {
            get { return selected; }
            set {
                if (value == selected || (value != null && !pages.Contains(value))) return;
                if (selected != null) selected.Hide();
                selected = value;
                if (selected != null) { selected.Show(); selected.BringToFront(); }
                if (SelectedIndexChanged != null) SelectedIndexChanged(this, EventArgs.Empty);
                Invalidate();
            }
        }

        public PanelTabs() {
            Dock = DockStyle.Fill;
            TabStop = true;
            AccessibleName = "右栏标签页";
            Controls.Add(Collapse);
            UpdateStripHeight();
            SetStyle(ControlStyles.Selectable | ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint |
                ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            overflow.Opened += (sender, args) => Invalidate();
            overflow.Closed += (sender, args) => Invalidate();
            overflow.Closing += (sender, args) => {
                if (args.CloseReason == ToolStripDropDownCloseReason.AppClicked && overflowBounds.Contains(PointToClient(MousePosition)))
                    args.Cancel = true;
            };
            Disposed += (sender, args) => { toolTip.Dispose(); overflow.Dispose(); };
        }

        int ScaleStrip(int value) { return Math.Max(1, (int)Math.Round(value * (double)Font.Height / 15)); }
        void UpdateStripHeight() { Padding = new Padding(0, Math.Max(34, Font.Height + 18), 0, 0); }
        protected override void OnFontChanged(EventArgs args) { base.OnFontChanged(args); UpdateStripHeight(); }

        protected override void OnLayout(LayoutEventArgs args) {
            base.OnLayout(args);
            if (Collapse == null) return;
            int inset = ScaleStrip(4), buttonWidth = ScaleStrip(34);
            var bounds = new Rectangle(Math.Max(0, ClientSize.Width - inset - buttonWidth), inset, buttonWidth, Padding.Top - 2 * inset - 1);
            if (Collapse.Bounds != bounds) Collapse.Bounds = bounds;
        }

        public void AddPage(Page page) {
            pages.Add(page);
            page.Dock = DockStyle.Fill;
            page.Hide();
            Controls.Add(page);
            page.TextChanged += (sender, args) => Invalidate();
            Invalidate();
        }

        public void RemovePage(Page page) {
            if (page == selected) SelectedTab = null;
            pages.Remove(page);
            Controls.Remove(page);
            Invalidate();
        }

        List<KeyValuePair<Page, Rectangle>> LayoutTabs() {
            int inset = ScaleStrip(4), buttonWidth = ScaleStrip(28), gap = ScaleStrip(2), minimum = ScaleStrip(70);
            int room = Math.Max(0, ClientSize.Width - inset * 2 - ScaleStrip(34) - buttonWidth - gap * 2);
            bool crowded = PageCount > 0 && room < PageCount * minimum;
            if (crowded) room = Math.Max(0, room - buttonWidth - gap);
            int count = crowded ? Math.Min(PageCount, Math.Max(1, room / minimum)) : PageCount;
            var shown = pages.Take(count).ToList();
            if (selected != null && shown.Count != 0 && !shown.Contains(selected)) shown[shown.Count - 1] = selected;
            int width = count == 0 ? 0 : Math.Min(ScaleStrip(168), room / count);
            int left = inset, height = Padding.Top - 1;
            var result = new List<KeyValuePair<Page, Rectangle>>();
            foreach (var page in shown) {
                result.Add(new KeyValuePair<Page, Rectangle>(page, new Rectangle(left, 0, width, height)));
                left += width;
            }
            addBounds = new Rectangle(left + gap, 0, buttonWidth, height);
            overflowBounds = crowded ? new Rectangle(addBounds.Right + gap, 0, buttonWidth, height) : Rectangle.Empty;
            return result;
        }

        Rectangle CloseBounds(Rectangle tab) {
            int size = ScaleStrip(20);
            return new Rectangle(tab.Right - size - ScaleStrip(3), tab.Y + (tab.Height - size) / 2, size, size);
        }

        protected override void OnPaint(PaintEventArgs args) {
            base.OnPaint(args);
            var graphics = args.Graphics;
            int divider = Padding.Top - 1;
            using (var pen = new Pen(Colors.Line)) graphics.DrawLine(pen, 0, divider, Width, divider);
            foreach (var tab in LayoutTabs()) DrawTab(graphics, tab.Key, tab.Value);
            DrawAction(graphics, addBounds, "+");
            if (!overflowBounds.IsEmpty) DrawAction(graphics, overflowBounds, "⋯", overflow.Visible);
        }

        void DrawAction(Graphics graphics, Rectangle bounds, string text, bool expanded = false) {
            if (expanded || bounds.Contains(hover)) FillRound(graphics, Rectangle.Inflate(bounds, -1, -4), Colors.Hover, 6);
            TextRenderer.DrawText(graphics, text, Font, bounds, Colors.Text,
                TextFormatFlags.SingleLine | TextFormatFlags.VerticalCenter | TextFormatFlags.HorizontalCenter | TextFormatFlags.NoPrefix);
        }

        void DrawTab(Graphics graphics, Page page, Rectangle bounds) {
            var flags = TextFormatFlags.SingleLine | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix;
            var surface = Rectangle.Inflate(bounds, -1, -3);
            bool active = page == SelectedTab;
            if (active || bounds.Contains(hover)) FillRound(graphics, surface, active ? Colors.Surface : Colors.Hover, 6, active ? Colors.Line : (Color?)null);
            if (active && bounds.Width > 24) {
                using (var pen = new Pen(Colors.Accent, 2f))
                    graphics.DrawLine(pen, bounds.Left + 8, surface.Bottom - 1, bounds.Right - 8, surface.Bottom - 1);
            }
            if (bounds.Width < ScaleStrip(31)) return;
            var close = CloseBounds(bounds);
            var title = Rectangle.FromLTRB(bounds.Left + ScaleStrip(7), bounds.Top, close.Left, bounds.Bottom);
            bool closeHovered = close.Contains(hover);
            if (closeHovered) FillRound(graphics, close, active ? Colors.Hover : Colors.Surface, 5, active ? (Color?)null : Colors.Line);
            TextRenderer.DrawText(graphics, page.Text, Font, title, active ? Colors.Text : Colors.Soft, flags | TextFormatFlags.EndEllipsis);
            TextRenderer.DrawText(graphics, "×", Font, close, closeHovered ? Colors.Text : Colors.Soft, flags | TextFormatFlags.HorizontalCenter);
            if (active && Focused && ShowFocusCues && title.Width > 6) ControlPaint.DrawFocusRectangle(graphics, Rectangle.Inflate(title, -2, -4), Colors.Text, Colors.Surface);
        }

        protected override void OnMouseMove(MouseEventArgs args) {
            base.OnMouseMove(args);
            hover = args.Location;
            var tabs = LayoutTabs();
            var tab = tabs.FirstOrDefault(item => item.Value.Contains(hover));
            string hint = addBounds.Contains(hover) ? "新建标签页" : overflowBounds.Contains(hover) ? "所有标签页" :
                tab.Key == null ? null : CloseBounds(tab.Value).Contains(hover) ? "关闭标签页" : tab.Key.Text;
            if (toolTip.GetToolTip(this) != (hint ?? "")) toolTip.SetToolTip(this, hint);
            Invalidate();
        }

        protected override void OnMouseLeave(EventArgs args) { base.OnMouseLeave(args); hover = new Point(-1, -1); Invalidate(); }
        protected override void OnGotFocus(EventArgs args) { base.OnGotFocus(args); Invalidate(); }
        protected override void OnLostFocus(EventArgs args) { base.OnLostFocus(args); Invalidate(); }

        void ShowTabsMenu(Point point) {
            while (overflow.Items.Count != 0) {
                var previous = overflow.Items[0];
                overflow.Items.RemoveAt(0);
                previous.Dispose();
            }
            overflow.Renderer = new TabMenuRenderer(Colors);
            overflow.Font = Font;
            int width = Math.Max(ScaleStrip(128), Math.Min(ScaleStrip(280), Width - ScaleStrip(16)));
            foreach (var page in pages) {
                var item = new ToolStripMenuItem(page.Text) {
                    AutoSize = false, Size = new Size(width, ScaleStrip(32)), Checked = page == SelectedTab,
                    ToolTipText = page.Text, Font = page == SelectedTab ? TabMenuSelectedFont : Font
                };
                item.Click += (sender, args) => SelectedTab = page;
                overflow.Items.Add(item);
            }
            if (overflow.Items.Count != 0) overflow.Show(this, point, ToolStripDropDownDirection.BelowLeft);
        }

        protected override void OnMouseClick(MouseEventArgs args) {
            base.OnMouseClick(args);
            if (args.Button != MouseButtons.Left) return;
            var tabs = LayoutTabs();
            if (addBounds.Contains(args.Location)) { if (AddRequested != null) AddRequested(); return; }
            if (overflowBounds.Contains(args.Location)) {
                if (overflow.Visible) overflow.Close();
                else ShowTabsMenu(new Point(overflowBounds.Right, overflowBounds.Bottom + ScaleStrip(4)));
                return;
            }
            foreach (var tab in tabs) {
                if (!tab.Value.Contains(args.Location)) continue;
                if (CloseBounds(tab.Value).Contains(args.Location) && CloseRequested != null) CloseRequested(tab.Key);
                else SelectedTab = tab.Key;
                return;
            }
        }

        protected override bool ProcessCmdKey(ref Message message, Keys keyData) {
            if (PageCount != 0 && (keyData == (Keys.Control | Keys.Tab) || keyData == (Keys.Control | Keys.Shift | Keys.Tab))) {
                int step = (keyData & Keys.Shift) == Keys.Shift ? -1 : 1;
                SelectedTab = pages[selected == null ? 0 : (pages.IndexOf(selected) + step + PageCount) % PageCount];
                return true;
            }
            if (Focused && (keyData == Keys.Apps || keyData == (Keys.Shift | Keys.F10)) && PageCount != 0) {
                ShowTabsMenu(new Point(4, Padding.Top));
                return true;
            }
            if (Focused && keyData == Keys.Insert && AddRequested != null) { AddRequested(); return true; }
            if (Focused && keyData == Keys.Delete && selected != null && CloseRequested != null) { CloseRequested(selected); return true; }
            return base.ProcessCmdKey(ref message, keyData);
        }
    }

    class Pane : Panel {
        public readonly string Id;
        public readonly PanelTabs Tabs = new PanelTabs();
        public Page LastWeb;
        public bool Expanded;
        public bool ManuallyCollapsed;
        public Page Active { get { return Tabs.SelectedTab as Page; } }

        public Pane(string id) {
            Id = id;
            Dock = DockStyle.Fill;
            Font = ChromeFont;
            Controls.Add(Tabs);
        }
    }

    static Button ButtonFor(string text, string label, bool rounded = false) {
        var button = rounded ? new LauncherButton() : new Button();
        button.Text = text;
        button.Dock = DockStyle.Fill;
        button.AccessibleName = label;
        button.Margin = new Padding(2, 4, 2, 4);
        button.FlatStyle = FlatStyle.Flat;
        button.UseVisualStyleBackColor = false;
        button.Cursor = Cursors.Hand;
        button.FlatAppearance.BorderSize = 0;
        var tip = new ToolTip();
        tip.SetToolTip(button, label);
        button.Disposed += (sender, args) => tip.Dispose();
        return button;
    }

    static string Get(Dictionary<string, object> data, string key) {
        object value;
        return data.TryGetValue(key, out value) ? value as string : null;
    }

    static void Reply(object data) { Console.WriteLine(Json.Serialize(data)); Console.Out.Flush(); }
    static bool IsSession(string id) { return id != null && Regex.IsMatch(id, "^[a-f0-9]{32}$"); }
    static bool Web(string url) {
        Uri parsed;
        return !String.IsNullOrEmpty(url) && url.Length <= 4096 && !Regex.IsMatch(url, @"[\s\\\x00-\x1f\x7f]") &&
            Uri.TryCreate(url, UriKind.Absolute, out parsed) && (parsed.Scheme == "http" || parsed.Scheme == "https") &&
            parsed.Host.Length > 0 && parsed.Port != 0 && String.IsNullOrEmpty(parsed.UserInfo) && !parsed.Authority.Contains("@");
    }

    static string AddressUrl(string input) {
        input = input.Trim();
        if (input.Length == 0) throw new Exception("请输入网址。");
        if (Web(input)) return input;
        if (input.Contains("://") || Regex.IsMatch(input, @"^[a-zA-Z][a-zA-Z0-9+.-]*:(?!\d)"))
            throw new Exception("仅支持 HTTP 和 HTTPS 网页。");
        string url = "https://" + input;
        if (!Web(url)) throw new Exception("请输入有效的网页地址。");
        return url;
    }

    static string BareDomainUrl(string input) {
        if (input.StartsWith("/") || input.StartsWith(".") || input.Contains("://")) return null;
        string url = "https://" + input;
        Uri parsed;
        if (!Web(url) || !Uri.TryCreate(url, UriKind.Absolute, out parsed)) return null;
        return parsed.HostNameType == UriHostNameType.Dns && parsed.IdnHost.TrimEnd('.').Contains(".") ? url : null;
    }

    Pane GetPane(string id) {
        Pane pane;
        if (panes.TryGetValue(id, out pane)) return pane;
        pane = new Pane(id) { Visible = false };
        StyleChrome(pane, palette);
        panes.Add(id, pane);
        split.Panel2.Controls.Add(pane);
        pane.Tabs.SelectedIndexChanged += (sender, args) => UpdateSelection(pane);
        pane.Tabs.AddRequested += () => UserAction(() => { if (!pane.IsDisposed) NewBlank(pane); return Task.FromResult(true); }, true);
        pane.Tabs.CloseRequested += page => UserAction(() => {
            CloseTab(pane, page);
            if (!pane.IsDisposed && pane.Expanded && pane.Tabs.PageCount == 0) SetExpanded(pane, false, true);
            return Task.FromResult(true);
        }, true);
        pane.Tabs.Collapse.Click += (sender, args) => SetExpanded(pane, false, true);
        UpdateSelection(pane);
        return pane;
    }

    async void UserAction(Func<Task> action, bool queue = false) {
        if (!queue && operations.CurrentCount == 0) return;
        await operations.WaitAsync();
        try { await action(); }
        catch (Exception error) { MessageBox.Show(this, error.Message, "右侧面板", MessageBoxButtons.OK, MessageBoxIcon.Information); }
        finally { operations.Release(); }
    }

    void NewBlank(Pane pane) {
        NewTab(pane, "new", null).Address.Focus();
    }

    Page NewTab(Pane pane, string kind, string name) {
        if (pane.Tabs.PageCount >= TabLimit) throw new Exception("标签数量已达上限，请先关闭不需要的标签。");
        var page = new Page();
        ConfigureTab(pane, page, kind, name);
        pane.Tabs.AddPage(page);
        pane.Tabs.SelectedTab = page;
        return page;
    }

    void ConfigureTab(Pane pane, Page page, string kind, string name) {
        page.SetContent(kind, name);
        StyleChrome(page, palette);
        if (kind == "web") {
            page.Back.Click += (sender, args) => { if (!page.Busy && page.Core != null && page.Core.CanGoBack) page.Core.GoBack(); };
            page.Forward.Click += (sender, args) => { if (!page.Busy && page.Core != null && page.Core.CanGoForward) page.Core.GoForward(); };
            page.Reload.Click += (sender, args) => {
                if (page.Core == null) return;
                if (page.Busy) page.Core.Stop(); else page.Core.Reload();
            };
            SubmitAddressOnEnter(page.Address, () => UserAction(async () => {
                if (page.IsDisposed || page.Kind != "web") return;
                string url = AddressUrl(page.Address.Text);
                await PrepareWeb(pane, page);
                page.Core.Navigate(url);
            }, true));
            UpdateToolbar(page, false);
        }
        if (kind == "new") {
            SubmitAddressOnEnter(page.Address, () => UserAction(async () => {
                if (page.IsDisposed || page.Kind != "new" || page.PendingAction != null) return;
                string input = page.Address.Text.Trim();
                if (input.Length == 0) throw new Exception("请输入网址或文件路径。");
                string fallbackUrl = BareDomainUrl(input);
                if (Regex.IsMatch(input, @"^(https?:|www\.)", RegexOptions.IgnoreCase) ||
                    (fallbackUrl != null && input.IndexOfAny(new[] { ':', '?' }) >= 0)) {
                    string url = fallbackUrl ?? AddressUrl(input);
                    await OpenWebInBlank(pane, page, url, false);
                } else {
                    SetBlankPending(page, "file");
                    Reply(new { user_file = true, sid = pane.Id, tab_id = page.Id, path = input, workspace = draftWorkspace,
                        fallback_url = fallbackUrl });
                }
            }, true));
            page.OpenTerminal.Click += (sender, args) => UserAction(() => {
                SetBlankPending(page, "terminal");
                Reply(new { user_terminal = true, sid = pane.Id, tab_id = page.Id, workspace = draftWorkspace });
                return Task.FromResult(true);
            });
        }
        pane.Tabs.Invalidate();
    }

    static void SubmitAddressOnEnter(TextBox address, Action submit) {
        address.KeyDown += (sender, args) => {
            if (args.KeyData != Keys.Enter) return;
            args.SuppressKeyPress = true;
            submit();
        };
    }

    void RestoreBlank(Pane pane, Page page, string input) {
        if (pane.LastWeb == page) pane.LastWeb = null;
        ConfigureTab(pane, page, "new", null);
        page.Address.Text = input;
    }

    static void SetBlankPending(Page page, string action) {
        page.PendingAction = action;
        page.Address.ReadOnly = action != null;
        page.OpenTerminal.Enabled = action == null;
    }

    async Task OpenWebInBlank(Pane pane, Page page, string url, bool waitForNavigation) {
        string input = page.Address.Text;
        try {
            ConfigureTab(pane, page, "web", null);
            page.Address.Text = url;
            await PrepareWeb(pane, page);
            if (waitForNavigation) await Navigate(page.Core, url);
            else page.Core.Navigate(url);
        } catch {
            RestoreBlank(pane, page, input);
            throw;
        }
    }

    static void UpdateSelection(Pane pane) {
        var page = pane.Active;
        if (page != null && page.Kind == "web" && page.Loaded) pane.LastWeb = page;
    }

    static void UpdateToolbar(Page page, bool address) {
        var core = page.Core;
        if (address) page.Address.Text = core != null && Web(core.Source) ? core.Source : "";
        page.Back.Enabled = !page.Busy && core != null && core.CanGoBack;
        page.Forward.Enabled = !page.Busy && core != null && core.CanGoForward;
        page.Reload.Enabled = core != null && (page.Busy || Web(core.Source));
        page.Reload.Text = page.Busy ? "stop" : "";
    }

    static void CloseTab(Pane pane, Page page) {
        if (pane.IsDisposed || page == null || page.IsDisposed || !pane.Tabs.TabPages.Contains(page)) return;
        int index = pane.Tabs.TabPages.IndexOf(page);
        var active = pane.Active;
        if (pane.LastWeb == page) pane.LastWeb = null;
        if (active == page && pane.Tabs.PageCount > 1)
            pane.Tabs.SelectedTab = pane.Tabs.TabPages[index + 1 < pane.Tabs.PageCount ? index + 1 : index - 1];
        pane.Tabs.RemovePage(page);
        if (active != null && active != page) pane.Tabs.SelectedTab = active;
        page.Dispose();
        UpdateSelection(pane);
    }

    void SetExpanded(Pane pane, bool expanded, bool manual) {
        pane.Expanded = expanded;
        if (manual) pane.ManuallyCollapsed = !expanded;
        if (pane.Id == selected) RefreshPane();
    }

    void RefreshPane() {
        Pane pane;
        panes.TryGetValue(selected, out pane);
        bool expanded = workbench && pane != null && pane.Expanded;
        foreach (var item in panes.Values) item.Visible = expanded && item == pane;
        if (!expanded && !split.Panel2Collapsed) panelWidth = split.Panel2.Width;
        if (split.Panel2Collapsed == expanded) {
            split.Panel2Collapsed = !expanded;
            if (expanded) split.SplitterDistance = Math.Max(split.Panel1MinSize, split.Width - Math.Min(panelWidth, split.Width - split.Panel1MinSize - split.SplitterWidth) - split.SplitterWidth);
        }
        if (expanded) pane.BringToFront();
        if (chat.CoreWebView2 != null) chat.CoreWebView2.PostWebMessageAsJson(Json.Serialize(new { type = "panel-visibility", expanded = expanded }));
    }

    async Task<CoreWebView2> InitView(Pane pane, Page page) {
        if (environment == null) environment = CoreWebView2Environment.CreateAsync(null, Path.Combine(profile, "isolated"));
        var env = await environment;
        var options = env.CreateCoreWebView2ControllerOptions();
        options.ProfileName = "s" + pane.Id;
        options.IsInPrivateModeEnabled = true;
        await page.View.EnsureCoreWebView2Async(env, options);
        var core = page.Core;
        core.Settings.IsWebMessageEnabled = false;
        core.Settings.AreHostObjectsAllowed = false;
        core.Settings.AreDevToolsEnabled = false;
        core.Settings.AreDefaultScriptDialogsEnabled = false;
        core.DownloadStarting += (sender, args) => HandleDownload(page,args);
        core.PermissionRequested += (sender, args) => { args.State = CoreWebView2PermissionState.Deny; };
        core.LaunchingExternalUriScheme += (sender, args) => { args.Cancel = true; };
        return core;
    }

    async Task PrepareWeb(Pane pane, Page page) {
        if (page.Core != null) return;
        var core = await InitView(pane, page);
        AttachReviewEvents(page);
        core.NavigationStarting += (sender, args) => {
            if (!Web(args.Uri)) { args.Cancel = true; return; }
            page.Armed=null; page.FaultMode=null;
            if (page.NavigationId != args.NavigationId) page.Diagnostics.Reset();
            page.NavigationId = args.NavigationId;
            page.Busy = true;
            page.Loaded = false;
            UpdateToolbar(page, false);
        };
        core.NavigationCompleted += (sender, args) => {
            if (page.NavigationId != args.NavigationId) return;
            page.Busy = false;
            page.Loaded = args.IsSuccess && Web(core.Source);
            UpdateWebTitle(page);
            UpdateToolbar(page, true);
            if (pane.Active == page) UpdateSelection(pane);
        };
        core.SourceChanged += (sender, args) => UpdateToolbar(page, true);
        core.HistoryChanged += (sender, args) => UpdateToolbar(page, false);
        core.DocumentTitleChanged += (sender, args) => UpdateWebTitle(page);
        core.NewWindowRequested += (sender, args) => {
            args.Handled = true;
            if (!args.IsUserInitiated || !Web(args.Uri)) return;
            var url = args.Uri;
            if (Consume(page,"popup")) {
                BeginInvoke(new Action(async () => {
                    try { var child=await OpenWebTab(pane,url,true); page.Outcome=new {kind="popup",tab_id=child.Id,loaded=child.Loaded}; }
                    catch (Exception) { page.Outcome=new {kind="popup",state="failed"}; }
                }));
                return;
            }
            BeginInvoke(new Action(() => {
                if (!page.IsDisposed && page.Core == core) core.Navigate(url);
            }));
        };
        await page.Diagnostics.AttachNetwork(core);
        await page.Diagnostics.AttachConsole(core);
        page.View.Visible = true;
    }

    static void UpdateWebTitle(Page page) {
        var core = page.Core;
        if (!Web(core.Source)) return;
        string title = page.Loaded && !String.IsNullOrWhiteSpace(core.DocumentTitle) ? core.DocumentTitle.Trim() : new Uri(core.Source).Host;
        page.Text = title;
        page.ToolTipText = core.Source;
    }

    static Task Navigate(CoreWebView2 core, string url) { return WaitForNavigation(core, () => core.Navigate(url)); }

    static Task WaitForNavigation(CoreWebView2 core, Action startNavigation) {
        return WaitForNavigationAsync(core, () => { startNavigation(); return Task.FromResult(true); });
    }

    static async Task WaitForNavigationAsync(CoreWebView2 core, Func<Task> startNavigation) {
        var done = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        ulong navigation = 0;
        EventHandler<CoreWebView2NavigationStartingEventArgs> start = (sender, args) => { if (navigation == 0) navigation = args.NavigationId; };
        EventHandler<CoreWebView2NavigationCompletedEventArgs> end = (sender, args) => { if (args.NavigationId == navigation) done.TrySetResult(args.IsSuccess); };
        core.NavigationStarting += start;
        core.NavigationCompleted += end;
        try {
            await startNavigation();
            if (await Task.WhenAny(done.Task, Task.Delay(20000)) != done.Task) {
                if (navigation != 0) core.Stop();
                throw new Exception("页面加载超时。");
            }
            if (!await done.Task) throw new Exception("未确认页面加载成功。");
        } finally {
            core.NavigationStarting -= start;
            core.NavigationCompleted -= end;
        }
    }

    async Task<object> AddFile(Pane pane, Dictionary<string, object> file, Page blank = null) {
        string name = Get(file, "name"), kind = Get(file, "kind");
        if (String.IsNullOrWhiteSpace(name) || !new[] { "pdf", "markdown", "image", "editor", "reference" }.Contains(kind)) throw new Exception("不支持的文件标签。");
        string input = blank == null ? null : blank.Address.Text;
        var page = blank ?? NewTab(pane, kind, name);
        try {
            if (blank != null) ConfigureTab(pane, page, kind, name);
            if (kind == "editor" || kind == "reference") {
                var content = new FlowLayoutPanel { Dock = DockStyle.Fill, Padding = new Padding(22, 28, 22, 16), FlowDirection = FlowDirection.TopDown, WrapContents = false, AutoScroll = true };
                var heading = new Label { AutoSize = true, Text = Path.GetFileName(name), Font = HeadingFont };
                var label = new Label { AutoSize = true, Text = kind == "editor" ? "此文件由 VS Code 打开和编辑。" : Get(file, "message"), Tag = "secondary", Margin = new Padding(3, 8, 3, 10) };
                var edit = ButtonFor("在 VS Code 中打开", "在 VS Code 中打开文件");
                edit.Dock = DockStyle.None;
                edit.AutoSize = true;
                edit.Padding = new Padding(8, 3, 8, 3);
                edit.Tag = "primary";
                edit.Click += (sender, args) => {
                    try {
                        string path = Get(file, "path");
                        if (!File.Exists(path)) throw new IOException();
                        string normalized = path.Replace('\\', '/');
                        string escaped = String.Join("/", normalized.Split('/').Select(part => Regex.IsMatch(part, "^[A-Za-z]:$") ? part : Uri.EscapeDataString(part)));
                        object lineValue, columnValue;
                        if (file.TryGetValue("line", out lineValue) && lineValue is int && (int)lineValue > 0) {
                            var line = (int)lineValue;
                            var column = file.TryGetValue("column", out columnValue) && columnValue is int && (int)columnValue > 0 ? (int)columnValue : 1;
                            escaped += ":" + line + ":" + column;
                        }
                        Process.Start(new ProcessStartInfo("vscode://file/" + escaped) { UseShellExecute = true });
                    } catch (Exception) { MessageBox.Show(this, "无法打开文件。请确认文件仍存在，且已安装并注册 VS Code。", "VS Code"); }
                };
                content.Controls.Add(heading);
                content.Controls.Add(label);
                if (kind == "editor") content.Controls.Add(edit);
                else edit.Dispose();
                StyleChrome(content, palette);
                page.Controls.Add(content);
            } else {
                var bytes = Convert.FromBase64String(Get(file, "data"));
                var url = "https://preview.invalid/" + page.Id + "/document" + Get(file, "suffix");
                var core = await InitView(pane, page);
                var env = await environment;
                core.Settings.IsScriptEnabled = false;
                core.NewWindowRequested += (sender, args) => { args.Handled = true; };
                core.NavigationStarting += (sender, args) => { if (args.Uri != url) args.Cancel = true; };
                core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All);
                core.WebResourceRequested += (sender, args) => {
                    bool allowed = args.Request.Uri == url;
                    string mime = allowed ? Get(file, "mime") : "text/plain";
                    args.Response = env.CreateWebResourceResponse(allowed ? new MemoryStream(bytes) : null,
                        allowed ? 200 : 403, allowed ? "OK" : "Forbidden", "Content-Type: " + mime + "\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff");
                };
                await Navigate(core, url);
            }
        } catch {
            if (blank == null) CloseTab(pane, page);
            else {
                RestoreBlank(pane, page, input);
                SetBlankPending(page, "file");
            }
            throw;
        }
        return new { displayed = pane.Id == selected && workbench && pane.Expanded, opened = true, kind = kind, path = name, tab_id = page.Id };
    }

    static Page FindWeb(Pane pane, string id) {
        var pages = pane.Tabs.TabPages.OfType<Page>().Where(page => page.Kind == "web");
        if (id != null) return pages.FirstOrDefault(page => page.Id == id);
        if (pane.Active != null && pane.Active.Kind == "web" && pane.Active.Core != null) return pane.Active;
        return pane.LastWeb ?? pages.LastOrDefault(page => page.Loaded);
    }

    static async Task<object> ReadWeb(Page page, string site) {
        if (page == null || page.Core == null || !page.Loaded || page.Busy) throw new Exception("没有可读取的网页。请先打开网页或等待加载完成。");
        var core = page.Core;
        string script = "(/^https?:$/.test(location.protocol) && !location.username && !location.password" +
            (site == null ? "" : " && location.origin === " + Json.Serialize(site)) +
            ") ? {url:location.href,title:document.title.slice(0,500),text:(document.body?.innerText||'').slice(0,1500)} : null";
        var raw = await core.ExecuteScriptAsync(script);
        var result = Json.Deserialize<Dictionary<string, object>>(raw);
        if (result == null || !Web(Get(result, "url"))) throw new Exception("当前页不能读取或不在授权网站内。");
        result["tab_id"] = page.Id;
        return result;
    }

    [DllImport("user32.dll")]
    static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    static extern IntPtr GetShellWindow();

    [DllImport("user32.dll")]
    static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);

    [DllImport("user32.dll")]
    static extern bool AllowSetForegroundWindow(uint processId);

    [DllImport("shell32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    static extern IntPtr ILCreateFromPathW(string path);

    [DllImport("shell32.dll", ExactSpelling = true)]
    static extern int SHOpenFolderAndSelectItems(IntPtr item, uint count, IntPtr children, uint flags);

    void RevealMaintenanceFile(string path) {
        if (!File.Exists(path)) throw new Exception("CLI 文件已不存在或路径不可用。");
        var item = ILCreateFromPathW(path);
        if (item == IntPtr.Zero) throw new Exception("无法在文件资源管理器中定位 CLI。");
        try {
            uint shellProcess;
            var shell = GetShellWindow();
            if (GetForegroundWindow() == Handle && shell != IntPtr.Zero &&
                    GetWindowThreadProcessId(shell, out shellProcess) != 0 && shellProcess != 0)
                AllowSetForegroundWindow(shellProcess);
            Marshal.ThrowExceptionForHR(SHOpenFolderAndSelectItems(item, 0, IntPtr.Zero, 0));
        } finally {
            Marshal.FreeCoTaskMem(item);
        }
    }

    async Task<object> Run(Dictionary<string, object> message) {
        string id = Get(message, "sid"), op = Get(message, "op");
        Pane pane;
        if (op == "maintenance-reveal") {
            RevealMaintenanceFile(Get(message, "path"));
            return true;
        }
        if (op == "conversation-file" || op == "conversation-reveal") {
            if (!workbench || selected != id) throw new Exception("当前对话已切换，请重试。");
            if (op == "conversation-reveal") {
                var path = Get(message, "path");
                if (!File.Exists(path) || path.Contains('"')) throw new Exception("文件已不存在或路径不可用。");
                Process.Start(new ProcessStartInfo(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "explorer.exe"),
                    "/select,\"" + path + "\"") { UseShellExecute = false });
                return true;
            }
            pane = GetPane(id);
            SetExpanded(pane, true, true);
            return await AddFile(pane, (Dictionary<string, object>)message["file"]);
        }
        if (op == "user-file-error" || op == "user-terminal-error") {
            var blank = FindBlank(id, Get(message, "tab_id"));
            string action = op == "user-file-error" ? "file" : "terminal";
            if (blank != null && blank.PendingAction == action) {
                SetBlankPending(blank, null);
                if (workbench && selected == id && panes[id].Expanded)
                    MessageBox.Show(this, Get(message, "text"), action == "file" ? "打开文件" : "打开终端", MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
            return true;
        }
        if (op == "user-file") {
            var blank = FindBlank(id, Get(message, "tab_id"));
            if (blank == null || blank.PendingAction != "file" || !panes.TryGetValue(id, out pane)) throw new Exception("新标签页已关闭或不再等待文件。");
            return await AddFile(pane, (Dictionary<string, object>)message["file"], blank);
        }
        if (op == "user-file-web") {
            var blank = FindBlank(id, Get(message, "tab_id"));
            if (blank == null || blank.PendingAction != "file" || !panes.TryGetValue(id, out pane)) throw new Exception("新标签页已关闭或不再等待文件。");
            string fallbackUrl = BareDomainUrl(blank.Address.Text.Trim());
            if (fallbackUrl == null || fallbackUrl != Get(message, "url")) throw new Exception("请输入有效的网页地址。");
            await OpenWebInBlank(pane, blank, fallbackUrl, false);
            return true;
        }
        if (op == "user-terminal") {
            var blank = FindBlank(id, Get(message, "tab_id"));
            if (blank == null || blank.PendingAction != "terminal" || !panes.TryGetValue(id, out pane)) throw new Exception("新标签页已关闭或不再等待终端。");
            string input = blank.Address.Text;
            try {
                ConfigureTab(pane, blank, "terminal", "PowerShell");
                var terminal = new TerminalPane(Get(message, "workspace"));
                blank.Controls.Add(terminal);
                StyleChrome(terminal, palette);
                terminal.Start();
            } catch {
                RestoreBlank(pane, blank, input);
                SetBlankPending(blank, "terminal");
                throw;
            }
            return true;
        }
        if (!IsSession(id)) throw new Exception("会话 ID 无效。");
        if (op == "drop") {
            if (panes.TryGetValue(id, out pane)) { panes.Remove(id); pane.Dispose(); RefreshPane(); }
            return true;
        }
        if (op == "fill" || op == "click" || op == "hover" || op == "drag" || op == "set_checked" || op == "select_option" || op == "press_key" || op == "select_multiple") {
            panes.TryGetValue(id, out pane);
            return await RunElementAction(pane == null ? null : FindWeb(pane, Get(message, "tab_id")), op, message);
        }
        if (op == "approve_click" || op == "emulate" || op == "history" || op == "arm" || op == "outcome" || op == "fault" || op == "upload" || op == "evidence") {
            panes.TryGetValue(id,out pane);
            return await ReviewOperation(pane==null ? null : FindWeb(pane,Get(message,"tab_id")),op,message);
        }
        if (op == "wait_for" || op == "inspect" || op == "console" || op == "network" || op == "screenshot" || op == "reload") {
            panes.TryGetValue(id, out pane);
            var page = pane == null ? null : FindWeb(pane, Get(message, "tab_id"));
            return await RunDiagnostic(page, op, message);
        }
        if (op == "read" || op == "tabs") {
            panes.TryGetValue(id, out pane);
            if (op == "read") return await ReadWeb(pane == null ? null : FindWeb(pane, Get(message, "tab_id")), Get(message, "site"));
            if (pane == null) return new object[0];
            return pane.Tabs.TabPages.OfType<Page>().Where(page => page.Kind == "web" && page.Core != null && Web(page.Core.Source))
                .Select(page => new { tab_id = page.Id, url = page.Core.Source, title = page.Core.DocumentTitle, active = page == pane.Active, loaded = page.Loaded }).ToArray();
        }
        if (op != "open" && op != "file") throw new Exception("未知面板操作。");
        pane = GetPane(id);
        object reveal;
        if (message.TryGetValue("reveal", out reveal) && true.Equals(reveal)) SetExpanded(pane, true, true);
        else if (!pane.ManuallyCollapsed) SetExpanded(pane, true, false);
        if (op == "file") return await AddFile(pane, (Dictionary<string, object>)message["file"]);
        string url = Get(message, "url");
        if (!Web(url)) throw new Exception("仅支持 HTTP 和 HTTPS 网页。");
        string target = Get(message, "tab_id");
        if (target != null) {
            var page = FindWeb(pane, target);
            if (page == null || page.Core == null || page.Busy) throw new Exception("指定网页标签不存在或仍在加载。没有新建标签。");
            await Navigate(page.Core, url);
            return await ReadWeb(page, Get(message, "site"));
        }
        return await ReadWeb(await OpenWebTab(pane, url, true), Get(message, "site"));
    }

    async Task<Page> OpenWebTab(Pane pane, string url, bool waitForNavigation) {
        var current = pane.Active;
        if (current != null && current.Kind == "new" && current.PendingAction == null) {
            await OpenWebInBlank(pane, current, url, waitForNavigation);
            return current;
        }
        var tab = current != null && current.Kind == "web" && current.Core == null ? current : NewTab(pane, "web", null);
        await PrepareWeb(pane, tab);
        if (waitForNavigation) await Navigate(tab.Core, url);
        else tab.Core.Navigate(url);
        return tab;
    }

    async void Command(string line) {
        Dictionary<string, object> message;
        try { message = Json.Deserialize<Dictionary<string, object>>(line); }
        catch (Exception) { return; }
        if (message == null) return;
        await operations.WaitAsync();
        try { Reply(new { id = Get(message, "id"), value = await Run(message) }); }
        catch (Exception error) { Reply(new { id = Get(message, "id"), error = error.Message }); }
        finally { operations.Release(); }
    }

    Page FindBlank(string paneId, string tabId) {
        Pane pane;
        if (paneId == null || !panes.TryGetValue(paneId, out pane)) return null;
        return pane.Tabs.TabPages.OfType<Page>().FirstOrDefault(page => page.Kind == "new" && page.Id == tabId);
    }

    void ChatMessage(string message) {
        const string linkPrefix = "panel:link:";
        if (message.StartsWith(linkPrefix, StringComparison.Ordinal)) {
            if (!workbench) return;
            string url = message.Substring(linkPrefix.Length);
            var pane = GetPane(selected);
            UserAction(async () => {
                if (!Web(url)) throw new Exception("仅支持有效的 HTTP 和 HTTPS 网页地址。");
                if (pane.IsDisposed || !workbench || selected != pane.Id) return;
                SetExpanded(pane, true, true);
                await OpenWebTab(pane, url, false);
            }, true);
            return;
        }
        if (message == "panel:theme:light" || message == "panel:theme:dark") {
            palette = new PanelPalette(message == "panel:theme:dark");
            split.BackColor = palette.Line;
            split.Panel2.BackColor = palette.Canvas;
            foreach (var pane in panes.Values) StyleChrome(pane, palette);
            ApplyWindowChromeColors();
            return;
        }
        const string workspacePrefix = "panel:workspace:";
        if (message.StartsWith(workspacePrefix, StringComparison.Ordinal)) {
            draftWorkspace = message.Substring(workspacePrefix.Length);
            return;
        }
        if (message == "panel:toggle") {
            if (!workbench) return;
            var pane = GetPane(selected);
            SetExpanded(pane, !pane.Expanded, true);
            if (pane.Expanded && pane.Tabs.PageCount == 0) NewBlank(pane);
            return;
        }
        if (message == "panel:settings") workbench = false;
        else if (message == "" || IsSession(message)) { selected = message; workbench = true; }
        else return;
        RefreshPane();
    }

    PanelWindow(string url) {
        entry = url;
        Text = "Tri-Agent Workbench";
        AutoScaleDimensions = new SizeF(96F, 96F);
        AutoScaleMode = AutoScaleMode.Dpi;
        Width = 1460;
        Height = 900;
        MinimumSize = new Size(800, 500);
        StartPosition = FormStartPosition.CenterScreen;
        split.FixedPanel = FixedPanel.Panel2;
        split.BackColor = palette.Line;
        split.Panel2.BackColor = palette.Canvas;
        Controls.Add(split);
        split.Panel1.Controls.Add(chat);
        split.SplitterDistance = 790;
        split.Panel1MinSize = 350;
        split.Panel2MinSize = 330;
        split.Panel2Collapsed = true;
        InitializeWindowChrome();
        Shown += async (sender, args) => {
            try {
                var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(profile, "workbench"));
                await chat.EnsureCoreWebView2Async(env);
                var core = chat.CoreWebView2;
                string trusted = new Uri(entry).GetLeftPart(UriPartial.Authority);
                core.NavigationStarting += (source, request) => {
                    Uri uri;
                    if (!Uri.TryCreate(request.Uri, UriKind.Absolute, out uri) || uri.GetLeftPart(UriPartial.Authority) != trusted) request.Cancel = true;
                };
                core.NewWindowRequested += (source, request) => { request.Handled = true; };
                core.WebMessageReceived += (source, request) => {
                    Uri uri;
                    if (Uri.TryCreate(request.Source, UriKind.Absolute, out uri) && uri.GetLeftPart(UriPartial.Authority) == trusted) {
                        try {
                            var message = request.TryGetWebMessageAsString();
                            const string dropPrefix = "attachments:drop:";
                            if (!message.StartsWith(dropPrefix, StringComparison.Ordinal)) { ChatMessage(message); return; }
                            var id = message.Substring(dropPrefix.Length);
                            Guid requestId;
                            if (!Guid.TryParseExact(id, "D", out requestId)) return;
                            var paths = request.AdditionalObjects.OfType<CoreWebView2File>()
                                .Select(file => file.Path).Where(path => !String.IsNullOrWhiteSpace(path)).ToArray();
                            core.PostWebMessageAsJson(Json.Serialize(new { type = "attachment-drop", id, paths }));
                        } catch (Exception error) { Console.Error.WriteLine(error.Message); }
                    }
                };
                core.Navigate(entry);
                Reply(new { ready = true });
                var reader = new Thread(() => {
                    string line;
                    while ((line = Console.ReadLine()) != null) {
                        string copy = line;
                        BeginInvoke(new Action(() => Command(copy)));
                    }
                    BeginInvoke(new Action(Close));
                });
                reader.IsBackground = true;
                reader.Start();
            } catch (Exception error) { Console.Error.WriteLine(error.Message); Close(); }
        };
    }

    [STAThread]
    static void Main() {
        Application.EnableVisualStyles();
        Console.OutputEncoding = new System.Text.UTF8Encoding(false);
        var init = Json.Deserialize<Dictionary<string, object>>(Console.ReadLine());
        Application.Run(new PanelWindow(Get(init, "url")));
    }
}
