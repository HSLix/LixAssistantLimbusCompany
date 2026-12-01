using System;
using System.Collections.Generic;
using System.Threading;
using System.Threading.Tasks;

namespace LLC_BABEL.Models
{
    public sealed record HostMapping(CdnTarget Target, string Domain, string Ip);

    public interface IHostsWriteService
    {
        Task<string> UpdateAsync(
            IReadOnlyList<HostMapping> mappings,
            Action<string>? log = null,
            CancellationToken ct = default);

        Task<string> RestoreBackupAsync(
            Action<string>? log = null,
            CancellationToken ct = default);
    }
}
