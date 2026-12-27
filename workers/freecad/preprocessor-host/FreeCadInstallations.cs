using System.Text.RegularExpressions;

/// <summary>Finds the Python of every installed FreeCAD, newest version first.</summary>
public static class FreeCadInstallations
{
    public static IEnumerable<string> Find(params string[] roots) => roots
        .Where(Directory.Exists)
        .SelectMany(root => Directory.EnumerateDirectories(root, "FreeCAD*"))
        .Select(directory => (Version: VersionOf(directory), Python: Path.Combine(directory, "bin", "python.exe")))
        .Where(item => File.Exists(item.Python))
        .OrderByDescending(item => item.Version)
        .Select(item => item.Python);

    // The installer names the folder after the release, such as "FreeCAD 26.3". Compare numbers, not
    // text, so that 26.10 is newer than 26.3. A folder without a version comes last.
    private static Version VersionOf(string directory)
    {
        var match = Regex.Match(Path.GetFileName(directory), @"^FreeCAD[ _-]?(\d+\.\d+(?:\.\d+)?)", RegexOptions.IgnoreCase);
        return match.Success && Version.TryParse(match.Groups[1].Value, out var version) ? version : new Version(0, 0);
    }
}
