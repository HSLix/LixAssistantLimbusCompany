using System;
using System.Diagnostics;
using System.Threading;

namespace LLC_BABEL.Models
{
    public static class ProcessTermination
    {
        public static bool KillProcessTreeOnCancellation => true;

        public static CancellationTokenRegistration RegisterKillOnCancellation(Process process, CancellationToken ct) =>
            ct.Register(() =>
            {
                try
                {
                    if (!process.HasExited)
                        process.Kill(entireProcessTree: KillProcessTreeOnCancellation);
                }
                catch (InvalidOperationException)
                {
                }
                catch (NotSupportedException)
                {
                    TryKillWithoutTree(process);
                }
            });

        private static void TryKillWithoutTree(Process process)
        {
            try
            {
                if (!process.HasExited)
                    process.Kill();
            }
            catch
            {
            }
        }
    }
}
