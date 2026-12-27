using System.IO.Compression;
using System.Text.RegularExpressions;
using System.Xml;

/// <summary>Reads which FreeCAD saved a file, without starting FreeCAD.</summary>
public static class FreeCadDocument
{
    private const int MaxFiles = 4096;

    /// <summary>
    /// The newest release among the file and all files that it links to, or null if unknown.
    /// Throws InvalidDataException, with the name of the file, if one of them is damaged.
    /// </summary>
    public static Version? NewestRelease(string path)
    {
        Version? newest = null;
        var known = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var pending = new Queue<string>([Path.GetFullPath(path)]);
        while (pending.TryDequeue(out var file) && known.Count < MaxFiles)
        {
            // FreeCAD itself reports a missing file, with the object that needs it.
            if (!known.Add(file) || !File.Exists(file)) continue;
            // Links can also lead to other formats, which only FreeCAD can judge.
            if (known.Count > 1 && !file.EndsWith(".FCStd", StringComparison.OrdinalIgnoreCase)) continue;
            var (release, links) = Read(file);
            if (release is not null && (newest is null || release > newest)) newest = release;
            foreach (var link in links)
                try { pending.Enqueue(Path.GetFullPath(link, Path.GetDirectoryName(file)!)); }
                catch (Exception error) when (error is ArgumentException or NotSupportedException or PathTooLongException) { }
        }
        return newest;
    }

    private static (Version? Release, List<string> Links) Read(string file)
    {
        Version? release = null;
        var links = new List<string>();
        try
        {
            using var archive = ZipFile.OpenRead(file);
            if (archive.GetEntry("Document.xml") is not { } entry) throw Damaged(file);
            using var stream = entry.Open();
            using var reader = XmlReader.Create(stream, new XmlReaderSettings
            {
                DtdProcessing = DtdProcessing.Prohibit, XmlResolver = null, CheckCharacters = false
            });
            while (reader.Read())
            {
                if (reader.NodeType != XmlNodeType.Element) continue;
                if (reader.Depth == 0)
                {
                    // Such as "1.1R20260725 (Git shallow)".
                    var match = Regex.Match(reader.GetAttribute("ProgramVersion") ?? "", @"^\s*(\d{1,6})\.(\d{1,6})");
                    if (match.Success)
                        release = new Version(int.Parse(match.Groups[1].Value), int.Parse(match.Groups[2].Value));
                }
                else if (reader.LocalName.StartsWith("XLink", StringComparison.Ordinal)
                    && reader.GetAttribute("file") is { Length: > 0 } link)
                    links.Add(link);
            }
        }
        // No archive, or cut off.
        catch (InvalidDataException) { throw Damaged(file); }
        // Such as a file that another program has locked. That is not damage, so let FreeCAD try.
        catch (Exception error) when (error is IOException or XmlException
            or UnauthorizedAccessException or NotSupportedException) { }
        return (release, links);
    }

    private static InvalidDataException Damaged(string file) =>
        new($"{Path.GetFileName(file)} is not a FreeCAD document, or it is damaged. ({file})");
}
