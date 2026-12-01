using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace LLC_BABEL.Models
{
    internal sealed record CloudFrontHttpResponse(
        int StatusCode,
        bool HasApiGatewayHeader,
        string Body,
        TimeSpan Elapsed);

    internal interface ICloudFrontHttpTransport
    {
        Task<CloudFrontHttpResponse> SendAsync(
            CloudFrontEndpoint endpoint,
            IPAddress ip,
            TimeSpan timeout,
            CancellationToken ct);
    }

    internal sealed class CloudFrontTransportException : Exception
    {
        public CloudFrontTransportException(
            CloudFrontProbeFailure failure,
            string message,
            Exception? innerException = null)
            : base(message, innerException) =>
            Failure = failure;

        public CloudFrontProbeFailure Failure { get; }
    }

    public sealed class CloudFrontEndpointProbe : ICloudFrontEndpointProbe
    {
        private const int MaxNoticeBodyBytes = 32 * 1024;

        private readonly ICloudFrontHttpTransport _transport;
        private readonly TimeSpan _timeout;

        public CloudFrontEndpointProbe(TimeSpan? timeout = null)
            : this(new PinnedCloudFrontHttpTransport(), timeout ?? TimeSpan.FromSeconds(4))
        {
        }

        internal CloudFrontEndpointProbe(
            ICloudFrontHttpTransport transport,
            TimeSpan timeout)
        {
            _transport = transport;
            _timeout = timeout;
        }

        public async Task<CloudFrontProbeResult> ProbeAsync(
            CloudFrontEndpoint endpoint,
            IPAddress ip,
            CancellationToken ct = default)
        {
            ValidateEndpoint(endpoint);

            var stopwatch = Stopwatch.StartNew();
            using var deadlineCts = new CancellationTokenSource();
            deadlineCts.CancelAfter(_timeout);
            using var linkedCts = CancellationTokenSource.CreateLinkedTokenSource(
                ct,
                deadlineCts.Token);

            try
            {
                CloudFrontHttpResponse response = await _transport.SendAsync(
                    endpoint,
                    ip,
                    _timeout,
                    linkedCts.Token).ConfigureAwait(false);

                CloudFrontProbeFailure failure = ValidateResponse(
                    endpoint,
                    response.StatusCode,
                    response.HasApiGatewayHeader,
                    response.Body);

                return new CloudFrontProbeResult(
                    endpoint,
                    ip,
                    Success: failure == CloudFrontProbeFailure.None,
                    response.Elapsed,
                    response.StatusCode,
                    failure,
                    ErrorMessageForFailure(failure));
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
                throw;
            }
            catch (OperationCanceledException) when (deadlineCts.IsCancellationRequested)
            {
                return FailedResult(
                    endpoint,
                    ip,
                    stopwatch.Elapsed,
                    CloudFrontProbeFailure.Timeout);
            }
            catch (OperationCanceledException)
            {
                return FailedResult(
                    endpoint,
                    ip,
                    stopwatch.Elapsed,
                    CloudFrontProbeFailure.Canceled);
            }
            catch (CloudFrontTransportException exception)
            {
                ct.ThrowIfCancellationRequested();
                return FailedResult(
                    endpoint,
                    ip,
                    stopwatch.Elapsed,
                    exception.Failure);
            }
            catch (Exception exception) when (TryClassifyTransportFailure(exception, out _))
            {
                ct.ThrowIfCancellationRequested();
                TryClassifyTransportFailure(exception, out CloudFrontProbeFailure failure);
                return FailedResult(
                    endpoint,
                    ip,
                    stopwatch.Elapsed,
                    failure);
            }
        }

        internal static CloudFrontProbeFailure ValidateResponse(
            CloudFrontEndpoint endpoint,
            int statusCode,
            bool hasApiGatewayHeader,
            string body)
        {
            ValidateEndpoint(endpoint);

            bool isNotice = string.Equals(
                endpoint.Domain,
                CloudFrontEndpoint.Notice.Domain,
                StringComparison.OrdinalIgnoreCase);

            if (isNotice)
            {
                if (statusCode != 200)
                    return CloudFrontProbeFailure.HttpStatus;

                if (Encoding.UTF8.GetByteCount(body) > MaxNoticeBodyBytes)
                    return CloudFrontProbeFailure.BusinessContent;

                return body.Contains("latestUpdateDate", StringComparison.Ordinal)
                    && body.Contains("noticeDetailList", StringComparison.Ordinal)
                    ? CloudFrontProbeFailure.None
                    : CloudFrontProbeFailure.BusinessContent;
            }

            if (statusCode is < 200 or >= 500)
                return CloudFrontProbeFailure.HttpStatus;

            return hasApiGatewayHeader
                ? CloudFrontProbeFailure.None
                : CloudFrontProbeFailure.BusinessContent;
        }

        private static void ValidateEndpoint(CloudFrontEndpoint endpoint)
        {
            ArgumentNullException.ThrowIfNull(endpoint);

            Uri? probeUri = endpoint.ProbeUri;
            bool supportedDomain = string.Equals(
                    endpoint.Domain,
                    CloudFrontEndpoint.Api.Domain,
                    StringComparison.OrdinalIgnoreCase)
                || string.Equals(
                    endpoint.Domain,
                    CloudFrontEndpoint.Notice.Domain,
                    StringComparison.OrdinalIgnoreCase);
            bool validProbeUri = probeUri is not null
                && probeUri.IsAbsoluteUri
                && string.Equals(probeUri.Scheme, Uri.UriSchemeHttps, StringComparison.OrdinalIgnoreCase)
                && string.IsNullOrEmpty(probeUri.UserInfo)
                && string.Equals(probeUri.IdnHost, endpoint.Domain, StringComparison.OrdinalIgnoreCase);

            if (!supportedDomain || !validProbeUri)
            {
                throw new ArgumentException(
                    "Endpoint must identify a supported HTTPS CloudFront domain.",
                    nameof(endpoint));
            }
        }

        internal static bool TryClassifyTransportFailure(
            Exception exception,
            out CloudFrontProbeFailure failure)
        {
            if (ContainsException<AuthenticationException>(exception))
            {
                failure = CloudFrontProbeFailure.Tls;
                return true;
            }

            if (ContainsException<SocketException>(exception))
            {
                failure = CloudFrontProbeFailure.Connection;
                return true;
            }

            if (ContainsException<HttpRequestException>(exception)
                || ContainsException<IOException>(exception))
            {
                failure = CloudFrontProbeFailure.Network;
                return true;
            }

            failure = CloudFrontProbeFailure.None;
            return false;
        }

        private static bool ContainsException<TException>(Exception exception)
            where TException : Exception
        {
            if (exception is TException)
                return true;

            if (exception is AggregateException aggregateException)
            {
                foreach (Exception innerException in aggregateException.InnerExceptions)
                {
                    if (ContainsException<TException>(innerException))
                        return true;
                }

                return false;
            }

            return exception.InnerException is not null
                && ContainsException<TException>(exception.InnerException);
        }

        private static CloudFrontProbeResult FailedResult(
            CloudFrontEndpoint endpoint,
            IPAddress ip,
            TimeSpan elapsed,
            CloudFrontProbeFailure failure) =>
            new(
                endpoint,
                ip,
                Success: false,
                elapsed,
                StatusCode: null,
                failure,
                ErrorMessageForFailure(failure));

        private static string? ErrorMessageForFailure(CloudFrontProbeFailure failure) =>
            failure switch
            {
                CloudFrontProbeFailure.None => null,
                CloudFrontProbeFailure.Connection =>
                    "Connection to the endpoint failed.",
                CloudFrontProbeFailure.Timeout =>
                    "The endpoint probe timed out.",
                CloudFrontProbeFailure.Tls =>
                    "TLS negotiation or certificate validation failed.",
                CloudFrontProbeFailure.HttpStatus =>
                    "The endpoint returned an unacceptable HTTP status.",
                CloudFrontProbeFailure.BusinessContent =>
                    "The endpoint response did not contain the required validation signals.",
                CloudFrontProbeFailure.Canceled =>
                    "The endpoint probe was canceled.",
                CloudFrontProbeFailure.Network =>
                    "The endpoint probe failed due to a network error.",
                _ => "The endpoint probe failed.",
            };
    }

    internal sealed class PinnedCloudFrontHttpTransport : ICloudFrontHttpTransport
    {
        private const int MaxNoticeBodyBytes = 32 * 1024;
        private const int ReadBufferBytes = 8 * 1024;

        public async Task<CloudFrontHttpResponse> SendAsync(
            CloudFrontEndpoint endpoint,
            IPAddress ip,
            TimeSpan timeout,
            CancellationToken ct)
        {
            var stopwatch = Stopwatch.StartNew();

            using SocketsHttpHandler handler = CreateHandler(ip);
            using var client = new HttpClient(handler, disposeHandler: false)
            {
                Timeout = Timeout.InfiniteTimeSpan,
            };
            using var request = new HttpRequestMessage(HttpMethod.Get, endpoint.ProbeUri);
            request.Headers.UserAgent.ParseAdd("LLC_BABEL/1.0");

            try
            {
                using HttpResponseMessage response = await client.SendAsync(
                    request,
                    HttpCompletionOption.ResponseHeadersRead,
                    ct).ConfigureAwait(false);

                string body = await ReadRequiredBodyAsync(
                    endpoint,
                    (int)response.StatusCode,
                    response.Content,
                    ct).ConfigureAwait(false);
                stopwatch.Stop();

                return new CloudFrontHttpResponse(
                    (int)response.StatusCode,
                    response.Headers.Contains("x-amz-apigw-id"),
                    body,
                    stopwatch.Elapsed);
            }
            catch (OperationCanceledException)
            {
                throw;
            }
            catch (Exception exception)
                when (CloudFrontEndpointProbe.TryClassifyTransportFailure(exception, out _))
            {
                CloudFrontEndpointProbe.TryClassifyTransportFailure(
                    exception,
                    out CloudFrontProbeFailure failure);
                throw new CloudFrontTransportException(
                    failure,
                    exception.Message,
                    exception);
            }
        }

        internal static SocketsHttpHandler CreateHandler(IPAddress ip) =>
            new()
            {
                UseProxy = false,
                AllowAutoRedirect = false,
                ConnectCallback = (context, connectCt) =>
                    ConnectAsync(ip, context.DnsEndPoint.Port, connectCt),
            };

        internal static async Task<string> ReadRequiredBodyAsync(
            CloudFrontEndpoint endpoint,
            int statusCode,
            HttpContent content,
            CancellationToken ct)
        {
            bool shouldReadNoticeBody = statusCode == 200
                && string.Equals(
                    endpoint.Domain,
                    CloudFrontEndpoint.Notice.Domain,
                    StringComparison.OrdinalIgnoreCase);
            if (!shouldReadNoticeBody)
            {
                return string.Empty;
            }

            await using Stream stream = await content.ReadAsStreamAsync(ct).ConfigureAwait(false);
            return await ReadNoticeBodyAsync(stream, ct).ConfigureAwait(false);
        }

        internal static async Task<string> ReadNoticeBodyAsync(
            Stream stream,
            CancellationToken ct)
        {
            byte[] readBuffer = new byte[ReadBufferBytes];
            using var bodyBuffer = new MemoryStream(MaxNoticeBodyBytes + 1);
            int remaining = MaxNoticeBodyBytes + 1;

            while (remaining > 0)
            {
                int read = await stream.ReadAsync(
                    readBuffer.AsMemory(0, Math.Min(readBuffer.Length, remaining)),
                    ct).ConfigureAwait(false);
                if (read == 0)
                    break;

                bodyBuffer.Write(readBuffer, 0, read);
                remaining -= read;
            }

            return Encoding.UTF8.GetString(
                bodyBuffer.GetBuffer(),
                0,
                checked((int)bodyBuffer.Length));
        }

        private static async ValueTask<Stream> ConnectAsync(
            IPAddress ip,
            int port,
            CancellationToken ct)
        {
            var socket = new Socket(ip.AddressFamily, SocketType.Stream, ProtocolType.Tcp);
            try
            {
                await socket.ConnectAsync(
                    new IPEndPoint(ip, port),
                    ct).ConfigureAwait(false);
                return new NetworkStream(socket, ownsSocket: true);
            }
            catch
            {
                socket.Dispose();
                throw;
            }
        }
    }
}
