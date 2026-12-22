using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

internal static class ProgramLauncher
{
    [STAThread]
    private static void Main()
    {
        string installDirectory = AppDomain.CurrentDomain.BaseDirectory;
        string pythonPath = Path.Combine(installDirectory, "Python", "python.exe");
        string scriptPath = Path.Combine(installDirectory, "SC2_integration.py");

        if (!File.Exists(pythonPath))
        {
            ShowError("The private Python runtime was not found:\n" + pythonPath);
            return;
        }

        if (!File.Exists(scriptPath))
        {
            ShowError("The integration program file was not found:\n" + scriptPath);
            return;
        }

        try
        {
            StringBuilder output = new StringBuilder();
            StringBuilder error = new StringBuilder();
            using (Process process = new Process())
            {
                process.StartInfo = new ProcessStartInfo
                {
                    FileName = pythonPath,
                    Arguments = "\"" + scriptPath + "\"",
                    WorkingDirectory = installDirectory,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true
                };
                process.OutputDataReceived += (sender, eventArgs) =>
                    AppendOutput(output, eventArgs.Data);
                process.ErrorDataReceived += (sender, eventArgs) =>
                    AppendOutput(error, eventArgs.Data);

                if (!process.Start())
                {
                    ShowError("Windows could not start the private Python runtime.");
                    return;
                }

                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                process.WaitForExit();
                process.WaitForExit();

                if (process.ExitCode != 0)
                {
                    StringBuilder details = new StringBuilder(error.ToString());
                    if (output.Length > 0)
                    {
                        if (details.Length > 0)
                            details.AppendLine();
                        details.Append(output);
                    }

                    ShowError(
                        "The integration exited with code " + process.ExitCode + "." +
                        (details.Length > 0 ? "\n\n" + details : ""));
                }
            }
        }
        catch (Exception exception)
        {
            ShowError("Could not start the integration:\n" + exception.Message);
        }
    }

    private static void AppendOutput(StringBuilder buffer, string line)
    {
        if (line == null)
            return;

        lock (buffer)
        {
            if (buffer.Length < 20000)
                buffer.AppendLine(line);
        }
    }

    private static void ShowError(string message)
    {
        MessageBox.Show(
            message,
            "SC2 Neuro Integration",
            MessageBoxButtons.OK,
            MessageBoxIcon.Error);
    }
}
