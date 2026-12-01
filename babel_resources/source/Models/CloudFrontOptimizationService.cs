using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Diagnostics;
using System.Net;
using System.Runtime.ExceptionServices;
using System.Threading;
using System.Threading.Tasks;

namespace LLC_BABEL.Models
{
    public sealed record CloudFrontOptimizationProgress(
        double Percent,
        string Message);

    public sealed record CloudFrontOptimizationResult(
        IReadOnlyDictionary<string, CloudFrontSelectionResult> Results,
        bool TimedOut);

    public interface ICloudFrontOptimizationService
    {
        /// <summary>
        /// Optimizes both supported CloudFront endpoint domains independently.
        /// </summary>
        /// <remarks>
        /// For each invocation, the service calls <paramref name="log"/> and
        /// <c>progress.Report</c> synchronously and serially across both endpoint
        /// pipelines. Callbacks must return promptly and must not synchronously
        /// re-enter this optimization service or its shared endpoint selector.
        /// </remarks>
        Task<CloudFrontOptimizationResult> OptimizeAsync(
            Action<string>? log = null,
            IProgress<CloudFrontOptimizationProgress>? progress = null,
            CancellationToken ct = default);
    }

    public sealed class CloudFrontOptimizationService : ICloudFrontOptimizationService
    {
        private static readonly TimeSpan DefaultOverallTimeout =
            TimeSpan.FromSeconds(45);

        private readonly ICloudFrontDnsCandidateProvider _candidateProvider;
        private readonly ICloudFrontEndpointSelector _selector;
        private readonly TimeSpan _overallTimeout;

        public CloudFrontOptimizationService(
            ICloudFrontDnsCandidateProvider candidateProvider,
            ICloudFrontEndpointSelector selector,
            TimeSpan? overallTimeout = null)
        {
            ArgumentNullException.ThrowIfNull(candidateProvider);
            ArgumentNullException.ThrowIfNull(selector);

            _overallTimeout = overallTimeout ?? DefaultOverallTimeout;
            if (_overallTimeout <= TimeSpan.Zero)
                throw new ArgumentOutOfRangeException(nameof(overallTimeout));

            _candidateProvider = candidateProvider;
            _selector = selector;
        }

        public static CloudFrontOptimizationService CreateDefault()
        {
            var provider = CloudFrontDnsCandidateProvider.CreateDefault();
            var probe = new CloudFrontEndpointProbe(TimeSpan.FromSeconds(4));
            var selector = new CloudFrontEndpointSelector(probe, maxConcurrency: 6);
            return new CloudFrontOptimizationService(
                provider,
                selector,
                overallTimeout: TimeSpan.FromSeconds(45));
        }

        /// <inheritdoc />
        public async Task<CloudFrontOptimizationResult> OptimizeAsync(
            Action<string>? log = null,
            IProgress<CloudFrontOptimizationProgress>? progress = null,
            CancellationToken ct = default)
        {
            ct.ThrowIfCancellationRequested();
            long startedAt = Stopwatch.GetTimestamp();

            using var termination = new OptimizationTermination(
                ct,
                _overallTimeout);

            var callbackSync = new object();
            Action<string>? serializedLog = log is null
                ? null
                : message =>
                {
                    lock (callbackSync)
                    {
                        try
                        {
                            log(message);
                        }
                        catch (Exception exception)
                        {
                            throw new CallbackInvocationException(exception);
                        }
                    }
                };
            var progressTracker = new OptimizationProgressTracker(
                progress,
                callbackSync);
            var resultCollector = new DeadlineResultCollector(
                startedAt,
                _overallTimeout);

            var endpointTasks = new Task[CloudFrontEndpoint.All.Count];
            for (int index = 0; index < CloudFrontEndpoint.All.Count; index++)
            {
                endpointTasks[index] = OptimizeEndpointAsync(
                    CloudFrontEndpoint.All[index],
                    serializedLog,
                    progressTracker,
                    resultCollector,
                    termination.WorkToken);
            }

            Task allEndpoints = Task.WhenAll(endpointTasks);
            Task firstCompletion = await Task.WhenAny(
                termination.ReasonSignal,
                allEndpoints).ConfigureAwait(false);

            if (ReferenceEquals(firstCompletion, allEndpoints))
            {
                termination.StopDeadline();
                try
                {
                    await allEndpoints.ConfigureAwait(false);
                    return resultCollector.CreateResult();
                }
                catch (CallbackInvocationException exception)
                {
                    exception.RethrowOriginal();
                    throw;
                }
                catch (EndpointCancellationException exception)
                {
                    exception.RethrowOriginal();
                    throw;
                }
                catch (OperationCanceledException)
                {
                    if (!termination.TryGetReason(out TerminationReason reason))
                        throw;

                    return CompleteTermination(reason, resultCollector, ct);
                }
            }

            TerminationReason terminationReason =
                await termination.ReasonSignal.ConfigureAwait(false);
            if (terminationReason == TerminationReason.Deadline)
                resultCollector.MarkTimedOut();

            try
            {
                await allEndpoints.ConfigureAwait(false);
            }
            catch (CallbackInvocationException exception)
            {
                exception.RethrowOriginal();
                throw;
            }
            catch (EndpointCancellationException exception)
            {
                exception.RethrowOriginal();
                throw;
            }
            catch (OperationCanceledException)
                when (termination.WorkToken.IsCancellationRequested)
            {
            }

            return CompleteTermination(terminationReason, resultCollector, ct);
        }

        private static CloudFrontOptimizationResult CompleteTermination(
            TerminationReason reason,
            DeadlineResultCollector resultCollector,
            CancellationToken callerToken)
        {
            if (reason == TerminationReason.Caller)
            {
                callerToken.ThrowIfCancellationRequested();
                throw new OperationCanceledException(callerToken);
            }

            resultCollector.MarkTimedOut();
            return resultCollector.CreateResult();
        }

        private async Task OptimizeEndpointAsync(
            CloudFrontEndpoint endpoint,
            Action<string>? log,
            OptimizationProgressTracker progressTracker,
            DeadlineResultCollector resultCollector,
            CancellationToken ct)
        {
            try
            {
                await OptimizeEndpointCoreAsync(
                    endpoint,
                    log,
                    progressTracker,
                    resultCollector,
                    ct).ConfigureAwait(false);
            }
            catch (OperationCanceledException exception)
                when (!ct.IsCancellationRequested)
            {
                throw new EndpointCancellationException(exception);
            }
        }

        private async Task OptimizeEndpointCoreAsync(
            CloudFrontEndpoint endpoint,
            Action<string>? log,
            OptimizationProgressTracker progressTracker,
            DeadlineResultCollector resultCollector,
            CancellationToken ct)
        {
            IReadOnlyList<IPAddress> candidates;
            try
            {
                candidates =
                    await _candidateProvider.GetCandidatesAsync(
                        endpoint.Domain,
                        log,
                        ct).ConfigureAwait(false)
                    ?? Array.Empty<IPAddress>();
                ct.ThrowIfCancellationRequested();
            }
            catch (OperationCanceledException)
            {
                throw;
            }
            catch (Exception exception)
                when (exception is not CallbackInvocationException)
            {
                CompleteEndpointFailure(
                    endpoint,
                    exception,
                    log,
                    progressTracker,
                    resultCollector,
                    ct);
                return;
            }

            progressTracker.CandidateDiscoveryCompleted(
                endpoint,
                candidates.Count);

            CloudFrontSelectionResult? result;
            try
            {
                result =
                    await _selector.SelectAsync(
                        endpoint,
                        candidates,
                        log,
                        progressTracker.ForEndpoint(endpoint),
                        ct).ConfigureAwait(false);
                ct.ThrowIfCancellationRequested();
            }
            catch (OperationCanceledException)
            {
                throw;
            }
            catch (Exception exception)
                when (exception is not CallbackInvocationException)
            {
                CompleteEndpointFailure(
                    endpoint,
                    exception,
                    log,
                    progressTracker,
                    resultCollector,
                    ct);
                return;
            }

            progressTracker.EndpointCompleted(
                endpoint,
                result is null
                    ? $"{endpoint.Domain}: optimization complete; using DNS fallback."
                    : $"{endpoint.Domain}: optimization complete.");
            ct.ThrowIfCancellationRequested();
            resultCollector.Complete(endpoint, result);
        }

        private static void CompleteEndpointFailure(
            CloudFrontEndpoint endpoint,
            Exception exception,
            Action<string>? log,
            OptimizationProgressTracker progressTracker,
            DeadlineResultCollector resultCollector,
            CancellationToken ct)
        {
            log?.Invoke(
                $"{endpoint.Domain}: optimization failed " +
                $"({exception.GetType().Name}); using DNS fallback.");
            progressTracker.EndpointCompleted(
                endpoint,
                $"{endpoint.Domain}: optimization failed; using DNS fallback.");
            ct.ThrowIfCancellationRequested();
            resultCollector.Complete(endpoint, result: null);
        }

        private sealed class DeadlineResultCollector
        {
            private readonly object _sync = new();
            private readonly long _startedAt;
            private readonly TimeSpan _timeout;
            private readonly Dictionary<string, CloudFrontSelectionResult> _results =
                new(StringComparer.OrdinalIgnoreCase);
            private bool _timedOut;

            public DeadlineResultCollector(long startedAt, TimeSpan timeout)
            {
                _startedAt = startedAt;
                _timeout = timeout;
            }

            public void Complete(
                CloudFrontEndpoint endpoint,
                CloudFrontSelectionResult? result)
            {
                lock (_sync)
                {
                    if (_timedOut ||
                        Stopwatch.GetElapsedTime(_startedAt) >= _timeout)
                    {
                        _timedOut = true;
                        return;
                    }

                    if (result is not null)
                        _results[endpoint.Domain] = result;
                }
            }

            public void MarkTimedOut()
            {
                lock (_sync)
                    _timedOut = true;
            }

            public CloudFrontOptimizationResult CreateResult()
            {
                lock (_sync)
                {
                    var snapshot = new Dictionary<string, CloudFrontSelectionResult>(
                        _results,
                        StringComparer.OrdinalIgnoreCase);
                    return new CloudFrontOptimizationResult(
                        new ReadOnlyDictionary<string, CloudFrontSelectionResult>(
                            snapshot),
                        _timedOut);
                }
            }
        }

        private sealed class CallbackInvocationException : Exception
        {
            private readonly ExceptionDispatchInfo _original;

            public CallbackInvocationException(Exception original)
                : base("A CloudFront optimization callback failed.", original)
            {
                _original = ExceptionDispatchInfo.Capture(original);
            }

            public void RethrowOriginal() => _original.Throw();
        }

        private sealed class EndpointCancellationException : Exception
        {
            private readonly ExceptionDispatchInfo _original;

            public EndpointCancellationException(
                OperationCanceledException original)
                : base("A CloudFront endpoint canceled independently.", original)
            {
                _original = ExceptionDispatchInfo.Capture(original);
            }

            public void RethrowOriginal() => _original.Throw();
        }

        private enum TerminationReason
        {
            Caller = 1,
            Deadline = 2,
        }

        private sealed class OptimizationTermination : IDisposable
        {
            private readonly CancellationTokenSource _deadlineSource = new();
            private readonly CancellationTokenSource _callerWorkSource = new();
            private readonly CancellationTokenSource _deadlineWorkSource = new();
            private readonly CancellationTokenSource _workSource;
            private readonly CancellationTokenRegistration _callerRegistration;
            private readonly CancellationTokenRegistration _deadlineRegistration;
            private readonly TaskCompletionSource<TerminationReason> _reasonSignal =
                new(TaskCreationOptions.RunContinuationsAsynchronously);
            private int _reason;

            public OptimizationTermination(
                CancellationToken callerToken,
                TimeSpan timeout)
            {
                _workSource = CancellationTokenSource.CreateLinkedTokenSource(
                    _callerWorkSource.Token,
                    _deadlineWorkSource.Token);
                _callerRegistration = callerToken.Register(
                    static state =>
                        ((OptimizationTermination)state!).Signal(
                            TerminationReason.Caller),
                    this);
                _deadlineRegistration = _deadlineSource.Token.Register(
                    static state =>
                        ((OptimizationTermination)state!).Signal(
                            TerminationReason.Deadline),
                    this);
                _deadlineSource.CancelAfter(timeout);
            }

            public CancellationToken WorkToken => _workSource.Token;

            public Task<TerminationReason> ReasonSignal => _reasonSignal.Task;

            public bool TryGetReason(out TerminationReason reason)
            {
                int value = Volatile.Read(ref _reason);
                reason = (TerminationReason)value;
                return value != 0;
            }

            public void StopDeadline() =>
                _deadlineSource.CancelAfter(Timeout.InfiniteTimeSpan);

            public void Dispose()
            {
                StopDeadline();
                _callerRegistration.Dispose();
                _deadlineRegistration.Dispose();
                _workSource.Dispose();
                _callerWorkSource.Dispose();
                _deadlineWorkSource.Dispose();
                _deadlineSource.Dispose();
            }

            private void Signal(TerminationReason reason)
            {
                if (Interlocked.CompareExchange(
                    ref _reason,
                    (int)reason,
                    comparand: 0) == 0)
                {
                    _reasonSignal.TrySetResult(reason);
                }

                CancellationTokenSource workSource =
                    reason == TerminationReason.Caller
                        ? _callerWorkSource
                        : _deadlineWorkSource;
                workSource.Cancel();
            }
        }

        private sealed class OptimizationProgressTracker
        {
            private readonly IProgress<CloudFrontOptimizationProgress>? _progress;
            private readonly object _callbackSync;
            private readonly Dictionary<string, double> _fractions =
                new(StringComparer.OrdinalIgnoreCase);

            public OptimizationProgressTracker(
                IProgress<CloudFrontOptimizationProgress>? progress,
                object callbackSync)
            {
                _progress = progress;
                _callbackSync = callbackSync;

                foreach (CloudFrontEndpoint endpoint in CloudFrontEndpoint.All)
                    _fractions[endpoint.Domain] = 0d;
            }

            public void CandidateDiscoveryCompleted(
                CloudFrontEndpoint endpoint,
                int candidateCount)
            {
                Report(
                    endpoint,
                    0.10d,
                    $"{endpoint.Domain}: DNS candidate discovery complete " +
                    $"({candidateCount} candidates).");
            }

            public IProgress<CloudFrontSelectionProgress>? ForEndpoint(
                CloudFrontEndpoint endpoint) => _progress is null
                    ? null
                    : new EndpointProgress(this, endpoint);

            public void EndpointCompleted(
                CloudFrontEndpoint endpoint,
                string message) => Report(endpoint, 1d, message);

            private void SelectionProgress(
                CloudFrontEndpoint endpoint,
                CloudFrontSelectionProgress progress)
            {
                double ratio = progress.Total <= 0
                    ? 0d
                    : Math.Clamp(
                        (double)progress.Completed / progress.Total,
                        0d,
                        1d);
                double fraction;
                string stage;
                switch (progress.Stage)
                {
                    case CloudFrontSelectionStage.Qualification:
                        fraction = 0.10d + (0.60d * ratio);
                        stage = "qualification";
                        break;
                    case CloudFrontSelectionStage.Finals:
                        fraction = 0.70d + (0.30d * ratio);
                        stage = "final measurements";
                        break;
                    default:
                        throw new ArgumentOutOfRangeException(
                            nameof(progress),
                            progress.Stage,
                            "Unknown selection stage.");
                }

                Report(
                    endpoint,
                    fraction,
                    $"{endpoint.Domain}: {stage} " +
                    $"{progress.Completed}/{progress.Total}.");
            }

            private void Report(
                CloudFrontEndpoint endpoint,
                double fraction,
                string message)
            {
                if (_progress is null)
                    return;

                lock (_callbackSync)
                {
                    double current = _fractions[endpoint.Domain];
                    double normalized = Math.Clamp(fraction, 0d, 1d);
                    if (normalized <= current)
                        return;

                    _fractions[endpoint.Domain] = normalized;
                    double total = 0d;
                    foreach (double endpointFraction in _fractions.Values)
                        total += endpointFraction;

                    try
                    {
                        _progress.Report(
                            new CloudFrontOptimizationProgress(
                                Percent: (total / _fractions.Count) * 100d,
                                Message: message));
                    }
                    catch (Exception exception)
                    {
                        throw new CallbackInvocationException(exception);
                    }
                }
            }

            private sealed class EndpointProgress :
                IProgress<CloudFrontSelectionProgress>
            {
                private readonly OptimizationProgressTracker _owner;
                private readonly CloudFrontEndpoint _endpoint;

                public EndpointProgress(
                    OptimizationProgressTracker owner,
                    CloudFrontEndpoint endpoint)
                {
                    _owner = owner;
                    _endpoint = endpoint;
                }

                public void Report(CloudFrontSelectionProgress value) =>
                    _owner.SelectionProgress(_endpoint, value);
            }
        }
    }
}
