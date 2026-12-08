using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Threading;
using Microsoft.Win32.SafeHandles;

static class ExitWatchdog {
    const int CleanupBudgetMs = 1500;

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool TerminateProcess(IntPtr process, uint exitCode);

    sealed class ProcessExit : WaitHandle {
        public ProcessExit(Process process) {
            SafeWaitHandle = new SafeWaitHandle(process.Handle, false);
        }

        public void TerminateIfRunning() {
            if (!WaitOne(0)) TerminateProcess(SafeWaitHandle.DangerousGetHandle(), 1);
        }
    }

    public static void Run(int backendId, int panelId, string signalName) {
        using (var backend = Process.GetProcessById(backendId))
        using (var panel = Process.GetProcessById(panelId))
        using (var backendExit = new ProcessExit(backend))
        using (var panelExit = new ProcessExit(panel))
        using (var signal = new EventWaitHandle(false, EventResetMode.ManualReset, signalName)) {
            Console.WriteLine("ready");
            Console.Out.Flush();
            if (WaitHandle.WaitAny(new WaitHandle[] { signal, backendExit, panelExit }) != 0) return;
            var clock = Stopwatch.StartNew();
            if (panelExit.WaitOne(CleanupBudgetMs) &&
                backendExit.WaitOne(Math.Max(0, CleanupBudgetMs - (int)clock.ElapsedMilliseconds))) return;
            panelExit.TerminateIfRunning();
            panelExit.WaitOne(100);
            backendExit.TerminateIfRunning();
        }
    }
}
