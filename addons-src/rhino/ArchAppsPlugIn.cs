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

        protected override LoadReturnCode OnLoad(ref string errorMessage)
        {
            // Wait until Rhino has finished starting before running the bridge script.
            RhinoApp.Idle += StartOnce;
            return LoadReturnCode.Success;
        }

        private void StartOnce(object sender, EventArgs e)
        {
            RhinoApp.Idle -= StartOnce;
            Bridge.Toggle();
        }
    }

    internal static class Bridge
    {
        public static void Toggle()
        {
            try
            {
                var dir = Path.GetDirectoryName(typeof(ArchAppsPlugIn).Assembly.Location);
                var py = Path.Combine(dir, "arch_apps_rhino_bridge.py");
                if (!File.Exists(py))
                {
                    RhinoApp.WriteLine("ArchApps: the bridge file is missing (" + py + "). Restart Claude to reinstall it.");
                    return;
                }
                RhinoApp.RunScript("_-RunPythonScript \"" + py + "\"", false);
            }
            catch (Exception ex)
            {
                RhinoApp.WriteLine("ArchApps could not start: " + ex.Message);
            }
        }
    }

    /// <summary>Type ArchApps to switch the Claude connection off or on again.</summary>
    [CommandStyle(Style.ScriptRunner)]
    public class ArchAppsCommand : Command
    {
        public override string EnglishName => "ArchApps";

        protected override Result RunCommand(RhinoDoc doc, RunMode mode)
        {
            Bridge.Toggle();
            return Result.Success;
        }
    }
}
