// ArchApps for Rhino: starts the Claude connection automatically when Rhino opens.
// The connection itself is arch_apps_rhino_bridge.py, installed next to this plugin.
using System;
using System.IO;
using System.Runtime.InteropServices;
using Rhino;
using Rhino.Commands;
using Rhino.PlugIns;

[assembly: Guid("2f7c5a1e-8b3d-4e6a-9c41-5d2e8f0a7b13")]
[assembly: PlugInDescription(DescriptionType.Organization, "ArchApps")]
[assembly: PlugInDescription(DescriptionType.WebSite, "https://github.com/SeanRegev/architecture-apps-mcp")]

namespace ArchAppsRhino
{
    public class ArchAppsPlugIn : PlugIn
    {
        public override PlugInLoadTime LoadTime => PlugInLoadTime.AtStartup;

        private int _tries;
        private DateTime _next = DateTime.MinValue;

        protected override LoadReturnCode OnLoad(ref string errorMessage)
        {
            // Wait until Rhino has finished starting before running the bridge script.
            RhinoApp.Idle += StartWhenReady;
            return LoadReturnCode.Success;
        }

        /// <summary>Rhino can start with no file open (always possible on a Mac), and commands don't run
        /// without one. So wait for a file, and try a few times: starting twice does no harm.</summary>
        private void StartWhenReady(object sender, EventArgs e)
        {
            if (RhinoDoc.ActiveDoc == null || Command.InCommand() || DateTime.UtcNow < _next) return;
            RhinoApp.Idle -= StartWhenReady;   // running a script can fire Idle again
            if (Bridge.Run("arch_apps_rhino_bridge.py") || ++_tries >= 10) return;
            _next = DateTime.UtcNow.AddSeconds(2);
            RhinoApp.Idle += StartWhenReady;
        }
    }

    internal static class Bridge
    {
        public static bool Run(string script)
        {
            try
            {
                var dir = Path.GetDirectoryName(typeof(ArchAppsPlugIn).Assembly.Location);
                var py = Path.Combine(dir, script);
                if (!File.Exists(py))
                {
                    RhinoApp.WriteLine("ArchApps: a file is missing (" + py + "). Restart Claude to reinstall it.");
                    return true;   // trying again won't help
                }
                return RhinoApp.RunScript("_-RunPythonScript \"" + py + "\"", false);
            }
            catch (Exception ex)
            {
                RhinoApp.WriteLine("ArchApps could not start: " + ex.Message);
                return false;
            }
        }
    }

    /// <summary>Type ArchApps to connect Claude. Never disconnects, so it is always safe to type.</summary>
    [CommandStyle(Style.ScriptRunner)]
    public class ArchAppsCommand : Command
    {
        public override string EnglishName => "ArchApps";

        protected override Result RunCommand(RhinoDoc doc, RunMode mode)
        {
            return Bridge.Run("arch_apps_rhino_bridge.py") ? Result.Success : Result.Failure;
        }
    }

    /// <summary>Type ArchAppsOff to disconnect Claude from this Rhino.</summary>
    [CommandStyle(Style.ScriptRunner)]
    public class ArchAppsOffCommand : Command
    {
        public override string EnglishName => "ArchAppsOff";

        protected override Result RunCommand(RhinoDoc doc, RunMode mode)
        {
            return Bridge.Run("arch_apps_rhino_stop.py") ? Result.Success : Result.Failure;
        }
    }
}
