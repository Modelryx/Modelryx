using System.Text.RegularExpressions;

namespace Modelryx.LocalCad.Agent;

/// <summary>Reads the CAD format from a file name.</summary>
internal static class SourceFileName
{
    /// <summary>Creo keeps every save as a new file: part.prt.1, part.prt.2 and so on.</summary>
    public static bool HasSaveNumbers(string cadSystemId) => cadSystemId.Equals("creo", StringComparison.OrdinalIgnoreCase);

    public static string SystemId(WorkerFormat worker) => string.IsNullOrWhiteSpace(worker.CadSystemId)
        ? Regex.Replace(worker.CadSystem.ToLowerInvariant(), "[^a-z0-9]", "")
        : worker.CadSystemId;

    /// <summary>The file ending with its dot, without the save number of a Creo file.</summary>
    public static string Extension(string path, string cadSystemId) => Path.GetExtension(
        HasSaveNumbers(cadSystemId) ? Regex.Replace(path, @"(?<=\.[A-Za-z]+)\.[0-9]+\z", "") : path);
}
