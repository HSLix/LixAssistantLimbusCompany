using LLC_BABEL.Models;

internal static class SelfTest
{
    internal static async Task RunAsync(string work)
    {
        var directory = Directory.CreateDirectory(Path.Combine(work, $"babel-test-{Guid.NewGuid():N}"));
        try
        {
            string path = Path.Combine(directory.FullName, "hosts");
            var writer = new HostsWriter(path);
            string original = "127.0.0.1 localhost\r\n" +
                "# START-OF-LLC-BABEL-AMAZON\r\n" +
                "192.0.2.10 www.limbuscompanyapi.com\r\n" +
                "192.0.2.20 notice.limbuscompanyapi.com # preserve\r\n" +
                "# END-OF-LLC-BABEL-AMAZON\r\n";
            await File.WriteAllTextAsync(path, original);
            HostMapping[] mappings = [new(CdnTarget.CloudFront, CloudFrontEndpoint.Api.Domain, "192.0.2.11")];
            var changed = await writer.UpdateSelectedAsync(mappings, Console.Error.WriteLine, default);
            Check(changed.SetEquals([CloudFrontEndpoint.Api.Domain]), "Wrong changed domains.");
            string expected = original.Replace("192.0.2.10", "192.0.2.11");
            Check(await File.ReadAllTextAsync(path) == expected, "Other mappings or bytes changed.");
            Check(await File.ReadAllTextAsync(writer.BackupPath) == original, "Wrong backup.");
            changed = await writer.UpdateSelectedAsync(mappings, Console.Error.WriteLine, default);
            Check(changed.Count == 0 && await File.ReadAllTextAsync(writer.BackupPath) == original, "No-op changed backup.");
            changed = await writer.UpdateSelectedAsync([], Console.Error.WriteLine, default);
            Check(changed.Count == 0 && await File.ReadAllTextAsync(path) == expected, "No result changed hosts.");

            if (OperatingSystem.IsWindows())
            {
                using var locked = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
                try
                {
                    await writer.UpdateSelectedAsync(
                        [mappings[0] with { Ip = "192.0.2.12" }], Console.Error.WriteLine, default);
                    throw new InvalidOperationException("Locked hosts was replaced.");
                }
                catch (Exception error) when (error is IOException or UnauthorizedAccessException)
                {
                    Check(await File.ReadAllTextAsync(path) == expected &&
                        await File.ReadAllTextAsync(writer.BackupPath) == original, "Failed replace lost hosts or backup.");
                }
            }

            var nextChanges = await writer.UpdateSelectedAsync(
                [mappings[0] with { Ip = "192.0.2.12" }], Console.Error.WriteLine, default);
            Check(nextChanges.Count == 1 && await File.ReadAllTextAsync(writer.BackupPath) == expected,
                "Second update did not rotate the backup.");

            string malformed = expected.Replace("# END-OF-LLC-BABEL-AMAZON", "# missing end");
            await File.WriteAllTextAsync(path, malformed);
            try
            {
                await writer.UpdateSelectedAsync(mappings, Console.Error.WriteLine, default);
                throw new InvalidOperationException("Malformed block was accepted.");
            }
            catch (InvalidDataException)
            {
                Check(await File.ReadAllTextAsync(path) == malformed &&
                    await File.ReadAllTextAsync(writer.BackupPath) == expected, "Rejected write changed files.");
            }
            Console.WriteLine("Hosts self-test passed.");
        }
        finally
        {
            directory.Delete(recursive: true);
        }
    }

    private static void Check(bool condition, string message)
    {
        if (!condition)
            throw new InvalidOperationException(message);
    }
}
