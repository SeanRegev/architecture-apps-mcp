using System;
using System.IO;
using IronPython.Hosting;
using Microsoft.Scripting.Hosting;

namespace ArchApps.Revit.Python
{
    /// <summary>Runs arch_apps_revit.py and passes each request to its handle() function.</summary>
    public class PyHost : IPyHost
    {
        private readonly Func<string, object, string> _handle;

        public PyHost()
        {
            var dir = Path.GetDirectoryName(typeof(PyHost).Assembly.Location);
            ScriptEngine engine = IronPython.Hosting.Python.CreateEngine();
            var paths = engine.GetSearchPaths();
            paths.Add(Path.Combine(dir, "lib"));
            paths.Add(dir);
            engine.SetSearchPaths(paths);
            engine.Runtime.LoadAssembly(typeof(Autodesk.Revit.DB.Document).Assembly);
            engine.Runtime.LoadAssembly(typeof(Autodesk.Revit.UI.UIApplication).Assembly);
            var scope = engine.CreateScope();
            engine.ExecuteFile(Path.Combine(dir, "arch_apps_revit.py"), scope);
            _handle = scope.GetVariable<Func<string, object, string>>("handle");
        }

        public string Handle(string request, object uiapp) => _handle(request, uiapp);
    }
}
