// ArchApps for Revit: lets Claude read and edit the open project through the
// architecture-apps plugin. Listens on this computer only (127.0.0.1). Every
// request runs on Revit's main thread through an ExternalEvent.
using System;
using System.Collections.Concurrent;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Text;
using System.Threading;
using Autodesk.Revit.Attributes;
using Autodesk.Revit.UI;
#if NET8_0_OR_GREATER
using System.Runtime.Loader;
#endif

namespace ArchApps.Revit
{
    /// <summary>Implemented by ArchApps.Revit.Python, which hosts the Python engine.</summary>
    public interface IPyHost
    {
        string Handle(string request, object uiapp);
    }

    [Transaction(TransactionMode.Manual)]
    public class App : IExternalApplication
    {
        private static Server _server;

        public Result OnStartup(UIControlledApplication application)
        {
            try
            {
                _server = new Server();
                _server.Start();
                Log("started on port " + _server.Port);
            }
            catch (Exception ex)
            {
                Log("could not start: " + ex);
            }
            return Result.Succeeded;
        }

        public Result OnShutdown(UIControlledApplication application)
        {
            _server?.Stop();
            return Result.Succeeded;
        }

        internal static string Dir => Path.GetDirectoryName(typeof(App).Assembly.Location);

        internal static void Log(string text)
        {
            try
            {
                var home = Environment.GetEnvironmentVariable("ARCH_APPS_HOME");
                if (string.IsNullOrEmpty(home))
                    home = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "ArchApps");
                var logs = Path.Combine(home, "logs");
                Directory.CreateDirectory(logs);
                File.AppendAllText(Path.Combine(logs, "revit-addin.log"),
                    DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " " + text + Environment.NewLine);
            }
            catch { }
        }
    }

    internal class Job
    {
        public string Request;
        public string Response;
        public readonly ManualResetEventSlim Done = new ManualResetEventSlim(false);
    }

    internal class Handler : IExternalEventHandler
    {
        public readonly ConcurrentQueue<Job> Jobs = new ConcurrentQueue<Job>();
        private IPyHost _host;

        public void Execute(UIApplication app)
        {
            while (Jobs.TryDequeue(out var job))
            {
                try
                {
                    if (_host == null) _host = Loader.Create();
                    job.Response = Loader.Run(() => _host.Handle(job.Request, app));
                }
                catch (Exception ex)
                {
                    job.Response = "{\"ok\":false,\"error\":" + Json.Quote(ex.ToString()) + "}";
                }
                finally
                {
                    job.Done.Set();
                }
            }
        }

        public string GetName() => "ArchApps bridge";
    }

    internal class Server
    {
        private TcpListener _listener;
        private ExternalEvent _event;
        private Handler _handler;
        private volatile bool _alive;
        public int Port;

        public void Start()
        {
            Port = 47821;
            var env = Environment.GetEnvironmentVariable("ARCH_APPS_REVIT_PORT");
            if (!string.IsNullOrEmpty(env)) int.TryParse(env, out Port);
            _handler = new Handler();
            _event = ExternalEvent.Create(_handler);
            _listener = new TcpListener(IPAddress.Loopback, Port);
            _listener.Start();
            _alive = true;
            new Thread(AcceptLoop) { IsBackground = true, Name = "ArchApps listener" }.Start();
        }

        private void AcceptLoop()
        {
            while (_alive)
            {
                TcpClient client;
                try { client = _listener.AcceptTcpClient(); }
                catch { break; }
                ThreadPool.QueueUserWorkItem(_ => Serve(client));
            }
        }

        private void Serve(TcpClient client)
        {
            var utf8 = new UTF8Encoding(false);
            using (client)
            {
                try
                {
                    var stream = client.GetStream();
                    var line = new StreamReader(stream, utf8).ReadLine();
                    if (line == null) return;
                    var job = new Job { Request = line };
                    _handler.Jobs.Enqueue(job);
                    _event.Raise();
                    var response = job.Done.Wait(TimeSpan.FromMinutes(10))
                        ? job.Response
                        : "{\"ok\":false,\"error\":\"Revit was busy (a dialog or command may be open) and did not get to the request.\"}";
                    var bytes = utf8.GetBytes(response + "\n");
                    stream.Write(bytes, 0, bytes.Length);
                }
                catch (Exception ex)
                {
                    App.Log("request failed: " + ex.Message);
                }
            }
        }

        public void Stop()
        {
            _alive = false;
            try { _listener?.Stop(); } catch { }
        }
    }

    internal static class Loader
    {
#if NET8_0_OR_GREATER
        private static PyContext _context;
#endif

        public static IPyHost Create()
        {
            var path = Path.Combine(App.Dir, "ArchApps.Revit.Python.dll");
#if NET8_0_OR_GREATER
            _context = new PyContext(App.Dir);
            var asm = _context.LoadFromAssemblyPath(path);
#else
            var asm = Assembly.LoadFrom(path);
#endif
            return Run(() => (IPyHost)Activator.CreateInstance(asm.GetType("ArchApps.Revit.Python.PyHost", true)));
        }

        public static T Run<T>(Func<T> fn)
        {
#if NET8_0_OR_GREATER
            if (_context != null)
                using (_context.EnterContextualReflection())
                    return fn();
#endif
            return fn();
        }
    }

#if NET8_0_OR_GREATER
    /// <summary>Keeps this add-in's Python engine separate from other add-ins' copies.</summary>
    internal class PyContext : AssemblyLoadContext
    {
        private readonly string _dir;

        public PyContext(string dir) : base("ArchApps.Python", false) { _dir = dir; }

        protected override Assembly Load(AssemblyName name)
        {
            if (name.Name == "ArchApps.Revit") return typeof(App).Assembly;
            if (name.Name != null && name.Name.StartsWith("RevitAPI", StringComparison.OrdinalIgnoreCase)) return null;
            var path = Path.Combine(_dir, name.Name + ".dll");
            return File.Exists(path) ? LoadFromAssemblyPath(path) : null;
        }
    }
#endif

    internal static class Json
    {
        public static string Quote(string s)
        {
            var sb = new StringBuilder("\"");
            foreach (var c in s ?? "")
            {
                if (c == '"') sb.Append("\\\"");
                else if (c == '\\') sb.Append("\\\\");
                else if (c < 32 || c > 126) sb.Append("\\u").Append(((int)c).ToString("x4"));
                else sb.Append(c);
            }
            return sb.Append('"').ToString();
        }
    }
}
