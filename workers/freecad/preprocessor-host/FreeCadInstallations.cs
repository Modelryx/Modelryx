using System.Text.RegularExpressions;

/// <summary>An installed FreeCAD. The version is null if the folder name does not give it.</summary>
public sealed record FreeCadInstallation(Version? Version, string Python)
{
    /// <summary>Major and minor version; files do not record the patch version.</summary>
    public Version? Release => Version is null ? null : new Version(Version.Major, Version.Minor);
}

/// <summary>Finds the installed FreeCAD versions, and the right one for a file.</summary>
public static class FreeCadInstallations
{
    public static List<FreeCadInstallation> Find(params string[] roots) => roots
        .Where(Directory.Exists)
        .SelectMany(root => Directory.EnumerateDirectories(root, "FreeCAD*"))
        .Select(directory => new FreeCadInstallation(
            VersionOf(directory), Path.Combine(directory, "bin", "python.exe")))
        .Where(item => File.Exists(item.Python))
        .OrderByDescending(item => item.Version ?? new Version(0, 0))
        .ToList();

    /// <summary>
    /// Prefer the release that saved the file, so that packaged copies keep their format. Otherwise
    /// take the next newer one. An older one could lose features, so it is refused.
    /// </summary>
    public static FreeCadInstallation Select(IReadOnlyList<FreeCadInstallation> installed, Version? saved)
    {
        if (installed.Count == 0)
            throw new FileNotFoundException(
                "FreeCAD is not installed. Install it, or set MODELRYX_FREECAD_CMD to a Python executable that can import FreeCAD.");
        if (saved is null) return installed[0];
        var suitable = installed.Where(item => item.Release is not null && item.Release >= saved)
            .OrderBy(item => item.Release).ThenByDescending(item => item.Version).FirstOrDefault();
        // The version of an unnamed folder is unknown, so it can only be tried.
        return suitable ?? installed.FirstOrDefault(item => item.Version is null)
            ?? throw new InvalidOperationException(
                $"This file, or a file that it links to, was saved with FreeCAD {saved}. This computer has only FreeCAD "
                + string.Join(", ", installed.Select(item => item.Version))
                + $". Install FreeCAD {saved} or newer to open it.");
    }

    // The installer names the folder after the release, such as "FreeCAD 26.3". Compare numbers, not
    // text, so that 26.10 is newer than 26.3.
    private static Version? VersionOf(string directory)
    {
        var match = Regex.Match(Path.GetFileName(directory), @"^FreeCAD[ _-]?(\d+\.\d+(?:\.\d+)?)", RegexOptions.IgnoreCase);
        return match.Success && Version.TryParse(match.Groups[1].Value, out var version) ? version : null;
    }
}
