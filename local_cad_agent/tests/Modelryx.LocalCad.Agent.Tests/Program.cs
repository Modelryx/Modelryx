using System.IO.Compression;
using System.Net;
using System.Net.Sockets;
using System.Text.Json;
using Modelryx.LocalCad.Agent;

static void Assert(bool condition, string message)
{ if (!condition) throw new InvalidDataException("Assertion failed: " + message); }

// The test executable doubles as an independently installed preprocessor.
if (args.Length == 2)
{
    var output = args[1];
    if (File.ReadAllText(args[0]) == "missing reference fixture")
    {
        Console.WriteLine(JsonSerializer.Serialize(new {
            contract_version = "1.0", analyzer_version = "example-1", document_type = "ASSEMBLY",
            root_file = "root.example", root_logical_path = "root.example", files = Array.Empty<object>(),
            references = Array.Empty<object>(), missing_references = new[] { new { reference = "part.example", referenced_by = "root.example", kind = "document-reference" } },
            isolated_reopen_validated = false }));
        return;
    }
    var package = Path.Combine(output, "cad-package.zip");
    using (var zip = ZipFile.Open(package, ZipArchiveMode.Create))
        zip.CreateEntryFromFile(args[0], "root.example");
    Console.WriteLine(JsonSerializer.Serialize(new
    {
        contract_version = "1.0", analyzer_version = "example-1", document_type = "PART",
        root_file = "root.example", root_logical_path = "root.example", package = Path.GetFileName(package),
        files = new[] { new { logical_path = "root.example", is_root = true, document_type = "PART" } },
        references = Array.Empty<object>(), missing_references = Array.Empty<object>(),
        isolated_reopen_validated = true,
        bom_occurrences = new[] { new { occurrence_id = "configuration-specific-occurrence" } },
    }));
    return;
}

var assemblyFormat = new WorkerFormat("assembly", "Assembly CAD", "Assembly worker", "1.0",
    [".assembly", ".part", ".drawing"]);
var managedFile = JsonSerializer.Deserialize<DependencyFile>("{\"logical_path\":\"promoted.assembly\",\"is_root\":false,\"document_type\":\"ASSEMBLY\",\"managed_item\":false}");
Assert(managedFile?.ManagedItem == false && JsonSerializer.Serialize(managedFile).Contains("\"managed_item\":false"),
    "native file identity policy survives typed Local CAD Agent serialization");
var drawingFormat = new WorkerFormat("drawing", "Drawing CAD", "Drawing worker", "1.0", [".drawing"]);
var filters = NativeFilePicker.BuildFilters([drawingFormat, assemblyFormat]);
Assert(filters.Select(filter => filter.Name).SequenceEqual(new[] { "Assembly worker", "Drawing worker" }),
    "only registered systems are shown, sorted by name");
Assert(NativeFilePicker.SelectFile("shared.DRAWING", filters[0]).Worker?.Id == "assembly",
    "selected system determines shared-extension routing");
Assert(NativeFilePicker.SelectFile("shared.drawing", filters[1]).Worker?.Id == "drawing",
    "shared extension preserves the selected worker");
Assert(filters.All(filter => filter.CadSystem != "freecad"), "FreeCAD requires registration");
var freecad = new WorkerFormat("external-freecad", "FreeCAD", "FreeCAD", "1.0", [".fcstd"]);
var registered = NativeFilePicker.BuildFilters([freecad, assemblyFormat, drawingFormat]);
Assert(registered.Count == 3 && NativeFilePicker.SelectFile("part.FCStd", registered.Single(filter => filter.CadSystem == "freecad")).Worker?.Id == "external-freecad",
    "registered FreeCAD uses the external preprocessor");
var advertisedFreecad = freecad with { WorkerName = "Custom native server", SourceExtensions = [".fcstd", ".fcnext"] };
var advertisedFilter = NativeFilePicker.BuildFilters([advertisedFreecad]).Single();
Assert(advertisedFilter.Label == "Custom native server (*.fcnext;*.fcstd)",
    "picker name and every extension come from advertised capabilities");
Assert(NativeFilePicker.SelectFile("part.fcnext", advertisedFilter).Worker?.Id == freecad.Id,
    "worker-provided additional extensions are selectable without client changes");
var inventorPartWorker = new WorkerFormat("toronto-parts", "inventor", "Native part processing", "1.0",
    [".ipt"], "inventor", "Autodesk Inventor");
var inventorAssemblyWorker = new WorkerFormat("toronto-assembly", "Inventor Professional", "Assembly processing", "1.0",
    [".iam"], "inventor", "Autodesk Inventor");
var inventor = NativeFilePicker.BuildFilters([inventorPartWorker, inventorAssemblyWorker]).Single();
Assert(inventor.Label == "Autodesk Inventor (*.iam;*.ipt)", "catalog aliases share one picker entry");
Assert(NativeFilePicker.SelectFile("assembly.iam", inventor).Worker == inventorAssemblyWorker,
    "picker preserves the worker registration ID and its original CAD system");
var creoWorker = new WorkerFormat("creo", "creo", "Creo", "1.0", [".prt", ".asm", ".drw"], "creo", "PTC Creo");
var creo = NativeFilePicker.BuildFilters([creoWorker]).Single();
Assert(creo.Patterns.Split(';').Contains("*.prt") && creo.Patterns.Split(';').Contains("*.prt.*"),
    "the picker shows Creo files with a save number");
foreach (var name in new[] { "bracket.prt", "bracket.prt.3", "TOP.ASM.12" })
    Assert(NativeFilePicker.SelectFile(name, creo).Worker == creoWorker, $"{name} is a Creo file");
foreach (var name in new[] { "bracket.prt.bak", "bracket.3", "bracket.txt.3" })
    try
    {
        NativeFilePicker.SelectFile(name, creo);
        throw new Exception($"{name} was accepted.");
    }
    catch (InvalidOperationException error) when (error.Message.Contains("PTC Creo file type")) { }
var nx = NativeFilePicker.BuildFilters([new WorkerFormat("nx", "nx", "NX", "1.0", [".prt"], "nx", "Siemens NX")]).Single();
Assert(nx.Patterns == "*.prt", "only Creo files have save numbers");
try
{
    NativeFilePicker.SelectFile("bracket.prt.3", nx);
    throw new Exception("A Creo save number was accepted for NX.");
}
catch (InvalidOperationException error) when (error.Message.Contains("Siemens NX file type")) { }
var oldPayload = JsonSerializer.Deserialize<WorkerFormat>(
    "{\"id\":\"legacy\",\"cadSystem\":\"FreeCAD\",\"workerName\":\"Native worker\",\"workerVersion\":\"1.0\",\"sourceExtensions\":[\".fcstd\"]}",
    new JsonSerializerOptions(JsonSerializerDefaults.Web));
Assert(oldPayload?.CadSystemId is null && oldPayload?.WorkerName == "Native worker",
    "existing worker formats still deserialize without catalog fields");
try
{
    NativeFilePicker.SelectFile("model.part", filters[1]);
    throw new Exception("Unsupported extension was accepted.");
}
catch (InvalidOperationException error) when (error.Message.Contains("Drawing worker file type")) { }
var duplicates = NativeFilePicker.BuildFilters([drawingFormat, drawingFormat with { Id = "other" }]);
try
{
    NativeFilePicker.SelectFile("shared.drawing", duplicates.Single(filter => filter.CadSystem == "drawingcad"));
    throw new Exception("Ambiguous registrations were accepted.");
}
catch (InvalidOperationException error) when (error.Message.Contains("More than one registered")) { }
try
{
    await CadAnalyzer.AnalyzeAsync("unregistered.example", Path.GetTempPath(), CancellationToken.None);
    throw new Exception("Unregistered format was accepted.");
}
catch (InvalidOperationException error) when (error.Message.Contains("external CAD worker")) { }

var directory = Path.Combine(Path.GetTempPath(), "modelryx-agent-tests-" + Guid.NewGuid().ToString("N"));
Directory.CreateDirectory(directory);
var settingsPath = Path.Combine(AppContext.BaseDirectory, "settings.json");
var previousSettings = File.Exists(settingsPath) ? File.ReadAllBytes(settingsPath) : null;
try
{
    var executable = Path.Combine(AppContext.BaseDirectory,
        OperatingSystem.IsWindows() ? "Modelryx.LocalCad.Agent.Tests.exe" : "Modelryx.LocalCad.Agent.Tests");
    File.WriteAllText(settingsPath, JsonSerializer.Serialize(new
    {
        ExternalPreprocessors = new[] { new { Id = "example", CadSystem = "Example CAD", Version = "1.0",
            Executable = executable, Extensions = new[] { ".example" } },
            new { Id = "creo", CadSystem = "creo", Version = "1.0", Executable = executable, Extensions = new[] { ".prt" } } },
    }));
    var root = Path.Combine(directory, "root.example");
    File.WriteAllText(root, "native source");
    var output = Path.Combine(directory, "output");
    Directory.CreateDirectory(output);
    var worker = new WorkerFormat("example", "Example CAD", "Example worker", "1.0", [".example"]);
    var result = await CadAnalyzer.AnalyzeAsync(root, output, CancellationToken.None, worker);
    Assert(result.Report.IsolatedReopenValidated && result.Report.Files.Count == 1,
        "registered executable returns a validated neutral package");
    Assert(File.ReadAllText(root) == "native source", "source remains unchanged");
    Assert(result.Report.Evidence?.ContainsKey("bom_occurrences") == true &&
        JsonSerializer.Serialize(result.Report).Contains("configuration-specific-occurrence"), "native BOM evidence survives the agent report boundary");
    var numbered = Path.Combine(directory, "bracket.prt.3");
    File.WriteAllText(numbered, "native source");
    var numberedOutput = Path.Combine(directory, "numbered"); Directory.CreateDirectory(numberedOutput);
    Assert((await CadAnalyzer.AnalyzeAsync(numbered, numberedOutput, CancellationToken.None, creoWorker)).Report.IsolatedReopenValidated,
        "a Creo file with a save number reaches its preprocessor");
    var unsupportedReport = result.Report with { Evidence = new Dictionary<string, JsonElement> {
        ["managed_bom_supported"] = JsonSerializer.SerializeToElement(false) } };
    try
    {
        PackageContractValidator.Validate(unsupportedReport, result.PackagePath);
        throw new Exception("Unmapped native identities were accepted for managed BOM staging.");
    }
    catch (InvalidDataException error) when (error.Message.Contains("identity mapping")) { }
    File.WriteAllText(root, "missing reference fixture");
    var missingOutput = Path.Combine(directory, "missing"); Directory.CreateDirectory(missingOutput);
    try
    {
        await CadAnalyzer.AnalyzeAsync(root, missingOutput, CancellationToken.None, worker);
        throw new Exception("Incomplete dependency report was accepted.");
    }
    catch (InvalidDataException error) when (error.Message.Contains("part.example") && error.Message.Contains("root.example")) { }
}
finally
{
    if (previousSettings is null) File.Delete(settingsPath);
    else File.WriteAllBytes(settingsPath, previousSettings);
    Directory.Delete(directory, true);
}

// Startup cleanup removes expired selections and keeps the installed application.
var dataRoot = Path.Combine(Path.GetTempPath(), "modelryx-agent-prune-" + Guid.NewGuid().ToString("N"));
try
{
    var application = Path.Combine(dataRoot, "app");
    var expired = Path.Combine(dataRoot, Guid.NewGuid().ToString("N"));
    var recent = Path.Combine(dataRoot, Guid.NewGuid().ToString("N"));
    foreach (var folder in new[] { application, expired, recent })
    {
        Directory.CreateDirectory(folder);
        File.WriteAllText(Path.Combine(folder, "settings.json"), "{}");
    }
    foreach (var folder in new[] { application, expired })
        Directory.SetLastWriteTimeUtc(folder, DateTime.UtcNow.AddDays(-3));
    Modelryx.LocalCad.Agent.Program.PruneOldSelections(dataRoot);
    Assert(File.Exists(Path.Combine(application, "settings.json")), "cleanup keeps the installed application");
    Assert(!Directory.Exists(expired), "cleanup removes an expired selection");
    Assert(Directory.Exists(recent), "cleanup keeps a recent selection");
}
finally { if (Directory.Exists(dataRoot)) Directory.Delete(dataRoot, true); }

// A finished package is removed when its page was closed before the download.
{
    var workspaces = Directory.CreateTempSubdirectory("modelryx-agent-abandoned-").FullName;
    SelectionJob Add(Task<AnalysisOutput> analysis)
    {
        var id = Guid.NewGuid();
        var job = new SelectionJob(id, DateTimeOffset.UtcNow, Path.Combine(workspaces, id.ToString("N")), new(), analysis);
        Directory.CreateDirectory(job.Workspace);
        File.WriteAllText(Path.Combine(job.Workspace, "cad-package.zip"), "package");
        Modelryx.LocalCad.Agent.Program.Selections[id] = job;
        return job;
    }
    try
    {
        var finished = Add(Task.FromResult<AnalysisOutput>(null!));
        var failed = Add(Task.FromException<AnalysisOutput>(new InvalidDataException("failed")));
        var running = Add(new TaskCompletionSource<AnalysisOutput>().Task);
        var downloading = Add(Task.FromResult<AnalysisOutput>(null!));
        downloading.BeginDownload();
        var now = DateTimeOffset.UtcNow;
        Modelryx.LocalCad.Agent.Program.PruneAbandonedSelections(now.AddMinutes(30));
        Assert(Directory.Exists(finished.Workspace), "a recent package stays");
        Modelryx.LocalCad.Agent.Program.PruneAbandonedSelections(now.AddHours(2));
        Assert(!Directory.Exists(finished.Workspace) && !Directory.Exists(failed.Workspace), "abandoned packages are removed");
        Assert(Directory.Exists(running.Workspace) && Directory.Exists(downloading.Workspace),
            "a running analysis and a download are not interrupted");
        downloading.EndDownload();
        Modelryx.LocalCad.Agent.Program.PruneAbandonedSelections(now.AddHours(2));
        Assert(!Directory.Exists(downloading.Workspace) && Modelryx.LocalCad.Agent.Program.Selections.Count == 1,
            "a package is removed after an unfinished download");
    }
    finally
    {
        Modelryx.LocalCad.Agent.Program.Selections.Clear();
        Directory.Delete(workspaces, true);
    }
}

// A page on an unlisted origin can read the health refusal, and nothing else.
var probe = new TcpListener(IPAddress.Loopback, 0);
probe.Start();
var address = $"http://127.0.0.1:{((IPEndPoint)probe.LocalEndpoint).Port}/";
probe.Stop();
using (var listener = new HttpListener())
using (var client = new HttpClient())
{
    listener.Prefixes.Add(address);
    listener.Start();
    async Task<(HttpStatusCode Status, string? AllowedOrigin)> Send(HttpMethod method, string path, string origin)
    {
        using var request = new HttpRequestMessage(method, address + path);
        request.Headers.Add("Origin", origin);
        var pending = client.SendAsync(request);
        await Modelryx.LocalCad.Agent.Program.HandleAsync(await listener.GetContextAsync());
        using var response = await pending;
        return (response.StatusCode, response.Headers.TryGetValues("Access-Control-Allow-Origin", out var values)
            ? values.Single() : null);
    }
    const string unlisted = "http://unlisted.example:5173";
    Assert(await Send(HttpMethod.Get, "health", "http://localhost:5173")
        == (HttpStatusCode.OK, "http://localhost:5173"), "a listed origin reads health");
    Assert(await Send(HttpMethod.Get, "health", unlisted)
        == (HttpStatusCode.Forbidden, unlisted), "an unlisted origin can read the health refusal");
    Assert(await Send(HttpMethod.Post, "api/v1/selections", unlisted)
        == (HttpStatusCode.Forbidden, null), "an unlisted origin cannot start or read a selection");
    Assert(await Send(HttpMethod.Options, "api/v1/selections", unlisted)
        == (HttpStatusCode.Forbidden, null), "an unlisted origin fails the preflight");
}
Console.WriteLine("All local CAD agent contract tests passed.");
