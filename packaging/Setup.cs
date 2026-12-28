using System;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Windows.Forms;
using System.Runtime.InteropServices;

[assembly: AssemblyTitle("LifeTrace Setup")]

internal static class Setup {
    const string App = "LifeTrace.exe";
    const string Mark = "LifeTrace.installed";
    static readonly string Title = "LifeTrace " + Assembly.GetExecutingAssembly().GetCustomAttribute<AssemblyInformationalVersionAttribute>().InformationalVersion;

    static void EnsureLocal(string path) {
        if ((File.Exists(path) || Directory.Exists(path)) &&
            (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
            throw new IOException("安装目录或文件是链接。请选择便携版。");
    }
    static string Digest(string file) {
        using (var sha = SHA256.Create())
        using (var input = File.OpenRead(file))
            return BitConverter.ToString(sha.ComputeHash(input));
    }
    static void Write(string folder, Action<string,string> writeMarker = null) {
        if (writeMarker == null) writeMarker = File.WriteAllText;
        EnsureLocal(folder);
        Directory.CreateDirectory(folder);
        string app = Path.Combine(folder,App), marker = Path.Combine(folder,Mark);
        EnsureLocal(app);
        EnsureLocal(marker);
        if (File.Exists(app) && (!File.Exists(marker) || Digest(app) != File.ReadAllText(marker)))
            throw new IOException("目标位置已有其他或已改动的程序，已保留原文件。");
        var id = Guid.NewGuid().ToString("N");
        string tmp = Path.Combine(folder,id+".tmp"), previous = tmp+".old";
        string stagedMarker = tmp+".marker";
        try {
            using (var source = Assembly.GetExecutingAssembly().GetManifestResourceStream(App))
            using (var output = new FileStream(tmp, FileMode.CreateNew, FileAccess.Write))
                source.CopyTo(output);
            string hash = Digest(tmp);
            // Finish writing the new marker before touching either installed file.
            writeMarker(stagedMarker,hash);
            if (File.Exists(app)) File.Replace(tmp,app,previous);
            else File.Move(tmp,app);
            try {
                if (File.Exists(marker)) File.Replace(stagedMarker,marker,null);
                else File.Move(stagedMarker,marker);
            }
            catch {
                if (File.Exists(previous)) File.Replace(previous,app,null);
                else File.Delete(app);
                throw;
            }
            if (File.Exists(previous)) File.Delete(previous);
        }
        finally {
            if (File.Exists(tmp)) File.Delete(tmp);
            if (File.Exists(stagedMarker)) File.Delete(stagedMarker);
        }
    }
    static void Remove(string folder) {
        EnsureLocal(folder);
        string app = Path.Combine(folder,App), marker = Path.Combine(folder,Mark);
        EnsureLocal(marker);
        EnsureLocal(app);
        if (!File.Exists(marker)) throw new IOException("未找到本安装程序的记录。");
        if (File.Exists(app)) {
            if (Digest(app) != File.ReadAllText(marker)) throw new IOException("程序已变更，未删除。");
            File.Delete(app);
        }
        File.Delete(marker);
    }
    static void Shortcut(string folder, bool remove) {
        string link = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs),"LifeTrace.lnk");
        string exe = Path.Combine(folder,App);
        EnsureLocal(link);
        if (remove && !File.Exists(link)) return;
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        dynamic entry = shell.CreateShortcut(link);
        if (File.Exists(link) && !String.Equals((string)entry.TargetPath,exe,StringComparison.OrdinalIgnoreCase))
            throw new IOException("已有同名快捷方式，未覆盖。");
        if (remove) File.Delete(link);
        else {
            entry.TargetPath=exe;
            entry.WorkingDirectory=folder;
            entry.Arguments="";
            entry.Save();
        }
    }
    static bool WriteFails(string folder, Action<string,string> writeMarker = null) {
        try { Write(folder,writeMarker); }
        catch (IOException) { return true; }
        return false;
    }
    static int Check() {
        string temp = Path.Combine(Path.GetTempPath(),"LifeTrace-"+Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(temp);
        string app = Path.Combine(temp,App), marker = Path.Combine(temp,Mark);
        string keep = Path.Combine(temp,"unrelated");
        try {
            File.WriteAllText(keep,"sample");
            Directory.CreateDirectory(marker);
            if (!WriteFails(temp) || File.Exists(app) || Directory.GetFileSystemEntries(temp).Length != 2)
                return 9;
            Directory.Delete(marker);

            Write(temp);
            string nextHash = Digest(app);
            if (File.ReadAllText(marker) != nextHash) return 2;
            Remove(temp);
            if (File.Exists(app) || File.Exists(marker)) return 3;

            File.WriteAllText(app,"synthetic LifeTrace 1.9 program");
            string oldHash = Digest(app);
            File.WriteAllText(marker,oldHash,System.Text.Encoding.UTF8);
            string oldMarkerHash = Digest(marker);
            bool partialWrite = false;
            if (!WriteFails(temp,(path,hash) => {
                File.WriteAllText(path,hash.Substring(0,8));
                partialWrite = true;
                throw new IOException("Simulated incomplete marker write");
            }) || !partialWrite || Digest(app) != oldHash || Digest(marker) != oldMarkerHash)
                return 4;

            using (File.Open(marker,FileMode.Open,FileAccess.Read,FileShare.Read)) {
                if (!WriteFails(temp) || Digest(app) != oldHash || Digest(marker) != oldMarkerHash)
                    return 5;
            }
            if (Directory.GetFileSystemEntries(temp).Length != 3) return 6;

            Write(temp);
            if (Digest(app) != nextHash || File.ReadAllText(marker) != nextHash) return 7;
            Write(temp);
            Remove(temp);
            if (Directory.GetFileSystemEntries(temp).Length != 1 || File.ReadAllText(keep) != "sample")
                return 8;
            return 0;
        } catch {return 1;}
        finally { Directory.Delete(temp,true); }
    }
    [STAThread]
    static int Main(string[] args) {
        if (args.Length==1 && args[0]=="--self-test") return Check();
        Application.EnableVisualStyles();
        string folder=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Programs","LifeTrace");
        bool installed=File.Exists(Path.Combine(folder,Mark));
        string question = "将为当前用户安装程序并创建开始菜单快捷方式。\n"+folder+
            "\n\n请先退出 LifeTrace。安装与卸载均保留个人数据库、录音和归档。\n\n"+
            (installed ? "选择“是”更新，选择“否”卸载。" : "现在安装？");
        var choice=MessageBox.Show(question,Title,installed?MessageBoxButtons.YesNoCancel:MessageBoxButtons.OKCancel,
                                   MessageBoxIcon.Question);
        if (choice==DialogResult.Cancel) return 0;
        try {
            if (choice==DialogResult.No) {
                if (MessageBox.Show("确认卸载本机程序并移除开始菜单快捷方式？",Title,
                    MessageBoxButtons.OKCancel,MessageBoxIcon.Warning)!=DialogResult.OK) return 0;
                Remove(folder);
                Shortcut(folder,true);
                MessageBox.Show("已卸载。个人数据仍保留在当前账户。",Title);
            } else {
                Write(folder);
                try { Shortcut(folder,false); }
                catch { MessageBox.Show("程序已安装，无法创建快捷方式。请从以下目录打开。\n"+folder,Title); return 0; }
                MessageBox.Show("已安装。请从开始菜单启动。重新运行本安装程序可更新或卸载。",Title);
            }
            return 0;
        } catch (Exception ex) {
            MessageBox.Show(ex.Message,Title,MessageBoxButtons.OK,MessageBoxIcon.Error);
            return 1;
        }
    }
}
