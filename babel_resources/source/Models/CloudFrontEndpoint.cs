using System;
using System.Collections.Generic;
using System.Net;
using System.Threading;
using System.Threading.Tasks;

namespace LLC_BABEL.Models
{
    public sealed record CloudFrontEndpoint(string Label, string Domain, Uri ProbeUri)
    {
        public static CloudFrontEndpoint Api { get; } =
            new("www", "www.limbuscompanyapi.com", new Uri("https://www.limbuscompanyapi.com/"));

        public static CloudFrontEndpoint Notice { get; } =
            new("notice", "notice.limbuscompanyapi.com", new Uri("https://notice.limbuscompanyapi.com/"));

        public static IReadOnlyList<CloudFrontEndpoint> All { get; } =
            Array.AsReadOnly(new[] { Api, Notice });
    }

    public enum CloudFrontProbeFailure
    {
        None,
        Connection,
        Timeout,
        Tls,
        HttpStatus,
        BusinessContent,
        Canceled,
        Network,
    }

    public sealed record CloudFrontProbeResult(
        CloudFrontEndpoint Endpoint,
        IPAddress Ip,
        bool Success,
        TimeSpan Elapsed,
        int? StatusCode,
        CloudFrontProbeFailure Failure,
        string? ErrorMessage);

    public interface ICloudFrontEndpointProbe
    {
        Task<CloudFrontProbeResult> ProbeAsync(
            CloudFrontEndpoint endpoint,
            IPAddress ip,
            CancellationToken ct = default);
    }
}
