// Run: dotnet run --project workers/freecad/preprocessor-host-tests
using System.IO.Compression;

var root = Directory.CreateTempSubdirectory("modelryx-freecad-selection-").FullName;
try
{
    // Which installed version opens a file of a given release.
    var installed = FreeCadInstallations.Find(
        Programs("all", "FreeCAD 1.1", "FreeCAD 26.3", "FreeCAD 26.3.2", "FreeCAD 26.10"),
        Path.Combine(root, "missing"));
    foreach (var (saved, expected) in new[]
    {
        ("1.1", "FreeCAD 1.1"), ("26.3", "FreeCAD 26.3.2"), ("26.10", "FreeCAD 26.10"),
        ("0.21", "FreeCAD 1.1"), ("1.2", "FreeCAD 26.3.2"), ("26.4", "FreeCAD 26.10"),
    })
        Equal(Folder(FreeCadInstallations.Select(installed, new Version(saved))), expected, $"file of {saved}");
    Equal(Folder(FreeCadInstallations.Select(installed, null)), "FreeCAD 26.10", "unknown release");
    Refused(FreeCadInstallations.Find(Programs("old", "FreeCAD 1.1")),
        "saved with FreeCAD 26.3. This computer has only FreeCAD 1.1");
    Refused([], "FreeCAD is not installed");
    var custom = FreeCadInstallations.Find(Programs("custom", "FreeCAD", "FreeCAD 1.1"));
    Equal(Folder(FreeCadInstallations.Select(custom, new Version(26, 3))), "FreeCAD", "folder without a version");

    // Which release a file needs.
    Equal(FreeCadDocument.NewestRelease(Document("part.FCStd", "1.1R20260725 (Git shallow)")),
        new Version(1, 1), "part");
    Document("sub/new.FCStd", "26.3R1 (Git)", "../top.FCStd");
    Document("sub/middle.FCStd", "1.1R1", "new.FCStd");
    Equal(FreeCadDocument.NewestRelease(Document("top.FCStd", "1.0R1", "sub/middle.FCStd", "gone.FCStd")),
        new Version(26, 3), "a linked file of a linked file, in a circle");
    Equal(FreeCadDocument.NewestRelease(Document("none.FCStd", null)), null, "no version");

    // Damaged files are named, also when only a link leads to them.
    var text = Path.Combine(root, "text.FCStd");
    File.WriteAllText(text, "no archive");
    Damaged(text, "text.FCStd");
    var empty = Path.Combine(root, "empty.FCStd");
    File.WriteAllText(empty, "");
    Damaged(empty, "empty.FCStd");
    var cut = Document("cut.FCStd", "1.1R1");
    using (var stream = File.OpenWrite(cut)) stream.SetLength(stream.Length / 2);
    Damaged(cut, "cut.FCStd");
    var other = Path.Combine(root, "other.FCStd");
    using (var archive = ZipFile.Open(other, ZipArchiveMode.Create)) archive.CreateEntry("something.txt");
    Damaged(other, "other.FCStd");
    Damaged(Document("parent.FCStd", "1.1R1", "text.FCStd"), "text.FCStd");

    // These are no damage: another format behind a link, and a file that is in use.
    File.WriteAllText(Path.Combine(root, "model.step"), "ISO-10303-21;");
    Equal(FreeCadDocument.NewestRelease(Document("links-step.FCStd", "1.1R1", "model.step")),
        new Version(1, 1), "link to another format");
    var locked = Document("locked.FCStd", "1.1R1");
    if (OperatingSystem.IsWindows())
        using (File.Open(locked, FileMode.Open, FileAccess.ReadWrite, FileShare.None))
            Equal(FreeCadDocument.NewestRelease(locked), null, "file in use");
}
finally { Directory.Delete(root, recursive: true); }
Console.WriteLine("All FreeCAD selection tests passed.");

void Equal(object? actual, object? expected, string name)
{
    if (!Equals(actual, expected))
        throw new Exception($"{name}: expected {expected ?? "null"}, got {actual ?? "null"}");
}

void Refused(IReadOnlyList<FreeCadInstallation> versions, string part)
{
    try { FreeCadInstallations.Select(versions, new Version(26, 3)); }
    catch (Exception error) when (error.Message.Contains(part)) { return; }
    throw new Exception($"Expected a refusal with '{part}'");
}

void Damaged(string path, string name)
{
    try { FreeCadDocument.NewestRelease(path); }
    catch (InvalidDataException error) when (error.Message.StartsWith($"{name} is not a FreeCAD document")) { return; }
    throw new Exception($"Expected {name} to be reported as damaged");
}

string Programs(string name, params string[] folders)
{
    var programs = Path.Combine(root, name);
    foreach (var folder in folders)
    {
        Directory.CreateDirectory(Path.Combine(programs, folder, "bin"));
        File.WriteAllText(Path.Combine(programs, folder, "bin", "python.exe"), "");
    }
    return programs;
}

string Folder(FreeCadInstallation item) =>
    Path.GetFileName(Path.GetDirectoryName(Path.GetDirectoryName(item.Python)))!;

string Document(string name, string? version, params string[] links)
{
    var path = Path.Combine(root, name);
    Directory.CreateDirectory(Path.GetDirectoryName(path)!);
    using var archive = ZipFile.Open(path, ZipArchiveMode.Create);
    using var writer = new StreamWriter(archive.CreateEntry("Document.xml").Open());
    var attribute = version is null ? "" : $" ProgramVersion=\"{version}\"";
    writer.Write($"<?xml version='1.0' encoding='utf-8'?><!-- FreeCAD --><Document{attribute}>");
    foreach (var link in links)
        writer.Write($"<Properties><XLink file=\"{link}\" name=\"Body\"/></Properties>");
    writer.Write("<XLink file=\"\"/></Document>");
    return path;
}
