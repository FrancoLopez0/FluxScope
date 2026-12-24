using System;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

public static class Installer
{
    // Stage and back up outside plugins so KiCad only discovers one copy.
    public static string Install(string scripting)
    {
        string plugins = Path.Combine(scripting, "plugins");
        Directory.CreateDirectory(plugins);
        string stage = Path.Combine(scripting, "FluxScope-stage-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(stage);
        try
        {
            Assembly bundle = typeof(Installer).Assembly;
            foreach (string name in bundle.GetManifestResourceNames())
            {
                using (Stream input = bundle.GetManifestResourceStream(name))
                using (Stream output = File.Open(Path.Combine(stage, name), FileMode.CreateNew))
                    input.CopyTo(output);
            }
            return Activate(scripting, stage);
        }
        finally
        {
            if (Directory.Exists(stage)) Directory.Delete(stage, true);
        }
    }

    public static string Activate(string scripting, string stage)
    {
        string destination = Path.Combine(scripting, "plugins", "fluxscope");
        string backup = null;
        if (Directory.Exists(destination))
        {
            if ((File.GetAttributes(destination) & FileAttributes.ReparsePoint) != 0 ||
                !File.Exists(Path.Combine(destination, "plugin.py")) ||
                !File.Exists(Path.Combine(destination, "__init__.py")))
                throw new IOException("Check the existing folder before replacing it.\n" + destination);
            backup = Path.Combine(scripting, "FluxScope-backup-" +
                DateTime.Now.ToString("yyyyMMdd-HHmmss-fffffff"));
            Directory.Move(destination, backup);
        }
        try { Directory.Move(stage, destination); }
        catch
        {
            if (backup != null)
            {
                try { Directory.Move(backup, destination); }
                catch (IOException)
                {
                    throw new IOException("Restore the previous plugin manually from\n" + backup);
                }
            }
            throw;
        }
        return backup;
    }

    [STAThread]
    static void Main()
    {
        Application.EnableVisualStyles();
        string documents = Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments,
            Environment.SpecialFolderOption.DoNotVerify);
        if (String.IsNullOrEmpty(documents))
        {
            MessageBox.Show("Windows could not locate Documents. Use the manual ZIP.", "FluxScope");
            return;
        }
        string programs = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
        var form = new Form {
            Text = "FluxScope for KiCad " + typeof(Installer).Assembly.GetName().Version.ToString(3),
            Font = SystemFonts.MessageBoxFont, FormBorderStyle = FormBorderStyle.FixedDialog,
            ClientSize = new Size(490, 245), MaximizeBox = false, StartPosition = FormStartPosition.CenterScreen,
            AutoScaleMode = AutoScaleMode.Dpi
        };
        var versions = new ComboBox { Left = 20, Top = 54, Width = 210, DropDownStyle = ComboBoxStyle.DropDownList };
        string[] supported = { "10.0", "9.0" };
        int preferred = 0;
        foreach (string version in supported)
        {
            bool found = File.Exists(Path.Combine(programs, "KiCad", version, "bin", "pcbnew.exe"));
            if (found && preferred == 0) preferred = versions.Items.Count + 1;
            versions.Items.Add("KiCad " + version + (found ? " (detected)" : ""));
        }
        var path = new TextBox { Left = 20, Top = 98, Width = 450, Height = 50, Multiline = true, ReadOnly = true };
        var install = new Button { Left = 260, Top = 195, Width = 100, Height = 30 };
        var cancel = new Button { Left = 370, Top = 195, Width = 100, Height = 30, Text = "Cancel", DialogResult = DialogResult.Cancel };
        string scripting = null;
        versions.SelectedIndexChanged += delegate {
            scripting = Path.Combine(documents, "KiCad", supported[versions.SelectedIndex], "scripting");
            path.Text = Path.Combine(scripting, "plugins", "fluxscope");
            install.Text = Directory.Exists(path.Text) ? "Update" : "Install";
        };
        versions.SelectedIndex = Math.Max(0, preferred - 1);
        install.Click += delegate {
            string backup;
            try { backup = Install(scripting); }
            catch (Exception error)
            {
                MessageBox.Show(form, error.Message, "Installation failed", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
            MessageBox.Show(form, "Open PCB Editor and choose Tools > External Plugins > FluxScope." +
                (backup == null ? "" : "\n\nPrevious version saved in\n" + backup), "FluxScope installed");
            form.Close();
        };
        form.Controls.AddRange(new Control[] {
            new Label { Left = 20, Top = 20, AutoSize = true, Text = "Close KiCad, then choose the version to install FluxScope into." },
            versions, path,
            new Label { Left = 20, Top = 158, AutoSize = true, Text = "Updates keep a backup in the scripting folder." },
            install, cancel
        });
        form.CancelButton = cancel;
        Application.Run(form);
    }
}
