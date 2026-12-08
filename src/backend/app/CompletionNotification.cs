using System;
using System.IO;
using System.Media;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32;
using Windows.Data.Xml.Dom;
using Windows.UI.Notifications;

sealed class CompletionNotification : IDisposable {
    const string AppId = "TriAgentWorkbench.Desktop";
    const string ActivatorId = "{CA29330F-3C52-4AF6-9FC6-139DFA0769BD}";
    const int AppNotYetInNotificationSettings = unchecked((int)0x80070490);
    readonly MemoryStream sound = CreateChime();
    SoundPlayer player;
    ToastNotifier notifier;

    [DllImport("shell32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    static extern int SetCurrentProcessExplicitAppUserModelID(string appId);

    public static void SetAppIdentity() {
        SetCurrentProcessExplicitAppUserModelID(AppId);
    }

    public void Show() {
        if (notifier == null) {
            using (var key = Registry.CurrentUser.CreateSubKey(@"Software\Classes\AppUserModelId\" + AppId)) {
                key.SetValue("DisplayName", "Tri-Agent Workbench");
                key.SetValue("CustomActivator", ActivatorId);
            }
            notifier = ToastNotificationManager.CreateToastNotifier(AppId);
        }
        try {
            if (notifier.Setting != NotificationSetting.Enabled) return;
        } catch (Exception error) {
            if (error.HResult != AppNotYetInNotificationSettings) throw;
        }
        var xml = new XmlDocument();
        xml.LoadXml("<toast><visual><binding template=\"ToastGeneric\"><text>Tri-Agent Workbench</text>" +
            "<text>任务已完成。</text></binding></visual><audio silent=\"true\"/></toast>");
        notifier.Show(new ToastNotification(xml) { Tag = Guid.NewGuid().ToString("N"), Group = "completion" });
        if (player == null) player = new SoundPlayer(sound);
        player.Play();
    }

    static MemoryStream CreateChime() {
        const int rate = 22050;
        const int samplesPerNote = 3969;
        const int dataSize = samplesPerNote * 2 * sizeof(short);
        var stream = new MemoryStream();
        using (var wav = new BinaryWriter(stream, Encoding.ASCII, true)) {
            wav.Write(Encoding.ASCII.GetBytes("RIFF"));
            wav.Write(36 + dataSize);
            wav.Write(Encoding.ASCII.GetBytes("WAVEfmt "));
            wav.Write(16);
            wav.Write((short)1);
            wav.Write((short)1);
            wav.Write(rate);
            wav.Write(rate * sizeof(short));
            wav.Write((short)sizeof(short));
            wav.Write((short)16);
            wav.Write(Encoding.ASCII.GetBytes("data"));
            wav.Write(dataSize);
            foreach (double frequency in new[] { 659.25, 880.0 }) {
                for (int sample = 0; sample < samplesPerNote; sample++) {
                    double envelope = Math.Min(1.0, sample / 180.0) * Math.Pow(1.0 - sample / (double)samplesPerNote, 2);
                    wav.Write((short)(7200 * envelope * Math.Sin(2 * Math.PI * frequency * sample / rate)));
                }
            }
        }
        stream.Position = 0;
        return stream;
    }

    public void Dispose() {
        if (player != null) player.Dispose();
        sound.Dispose();
    }
}
