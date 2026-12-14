using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using Sam2Shared;

class SshTunnelChecks {
    const string Password="fixture-密码-DO-NOT-LOG";
    const string ClientId="11111111111111111111111111111111";
    static void Check(bool value,string reason){if(!value)throw new Exception(reason);}
    static int Main(string[] args){try{Run(args[0]).GetAwaiter().GetResult();Console.WriteLine("ALL SSH TUNNEL CHECKS PASSED");return 0;}catch(Exception error){Console.Error.WriteLine(error);return 1;}}
    static Task<TunnelReady> Start(ServiceTunnelClient client,string username,CancellationToken token){return client.StartAsync("other.example.org",22,username,Password,ClientId,"测试电脑",token);}
    static async Task Run(string helper){
        using(var client=new ServiceTunnelClient(helper,2500,300)) {
            var ready=await Start(client,"researcher",CancellationToken.None);
            Check(ready.Endpoint=="http://127.0.0.1:35891" && ready.AccessCode=="fixture-device-access-code","ready protocol damaged");
            int original=client.ProcessId;
            bool rejected=false;try{await Start(client,"researcher",CancellationToken.None);}catch(InvalidOperationException){rejected=true;}
            Check(rejected && original==client.ProcessId,"duplicate helper accepted");
            await client.StopAsync();Check(!Alive(original),"graceful stop leaked helper");
        }
        foreach(string mode in new[]{"foreign","secret-error","invalid-json"})using(var client=new ServiceTunnelClient(helper,2500,300)) {
            bool rejected=false;try{await Start(client,mode,CancellationToken.None);}catch(IOException error){rejected=true;Check(!error.ToString().Contains(Password),"password leaked in error");}
            Check(rejected,"invalid helper protocol accepted");await client.StopAsync();
        }
        using(var client=new ServiceTunnelClient(helper,2500,300))using(var cancel=new CancellationTokenSource()) {
            cancel.CancelAfter(150);var watch=Stopwatch.StartNew();
            try{await Start(client,"silent",cancel.Token);throw new Exception("cancel ignored");}catch(OperationCanceledException){}
            Check(watch.ElapsedMilliseconds<2500,"connecting cancellation blocked");await client.StopAsync();
        }
        using(var client=new ServiceTunnelClient(helper,100,300)) {
            bool timedOut=false;try{await Start(client,"silent",CancellationToken.None);}catch(IOException){timedOut=true;}
            Check(timedOut,"startup timeout ignored");await client.StopAsync();
        }
        using(var client=new ServiceTunnelClient(helper,2500,300)) {
            var notice=new TaskCompletionSource<string>();client.Disconnected+=message=>notice.TrySetResult(message);
            await Start(client,"disconnect",CancellationToken.None);
            Check(await Task.WhenAny(notice.Task,Task.Delay(3000))==notice.Task,"disconnect event missing");
            Check(!notice.Task.Result.Contains(Password),"disconnect exposed secret");await client.StopAsync();
        }
        using(var other=Process.Start(new ProcessStartInfo(helper,"--child"){UseShellExecute=false,CreateNoWindow=true}))
        using(var client=new ServiceTunnelClient(helper,2500,300)) {
            try {
                await Start(client,"stubborn",CancellationToken.None);
                int child=Int32.Parse(File.ReadAllText(helper+".child.pid"));int parent=client.ProcessId;
                await client.StopAsync();
                Check(!Alive(parent) && !Alive(child),"owned helper tree leaked");Check(!other.HasExited,"unrelated process was killed");
            } finally{if(!other.HasExited){other.Kill();other.WaitForExit();}}
        }
        SettingsChecks();
    }
    static bool Alive(int pid){try{using(var process=Process.GetProcessById(pid))return !process.HasExited;}catch(ArgumentException){return false;}}
    static void SettingsChecks(){
        string folder=Path.Combine(Path.GetTempPath(),"sam2-ssh-settings-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(folder);
        try {
            string path=Path.Combine(folder,"settings.dpapi");var json=new JavaScriptSerializer();byte[] entropy=Encoding.UTF8.GetBytes("SAM2Shared.Settings.v1");
            var old=new Dictionary<string,object>{{"Endpoint","http://legacy.example:18741"},{"AccessCode","legacy-do-not-drop"},{"FutureField","keep-me"}};
            File.WriteAllBytes(path,ProtectedData.Protect(Encoding.UTF8.GetBytes(json.Serialize(old)),entropy,DataProtectionScope.CurrentUser));
            var settings=SharedSettings.Load(path);Check(!settings.RememberPassword,"remember password must default off");
            Check(Regex.IsMatch(settings.ClientId,"^[0-9a-f]{32}$"),"device identity missing");string device=settings.ClientId;
            settings.Password=Password;settings.RememberPassword=false;settings.Save(path);
            byte[] raw=ProtectedData.Unprotect(File.ReadAllBytes(path),entropy,DataProtectionScope.CurrentUser);
            try {
                var saved=json.Deserialize<Dictionary<string,object>>(Encoding.UTF8.GetString(raw));
                Check(Convert.ToString(saved["Password"])=="","unchecked password persisted");
                Check(Convert.ToString(saved["AccessCode"])=="legacy-do-not-drop" && Convert.ToString(saved["FutureField"])=="keep-me","migration discarded old fields");
            } finally{Array.Clear(raw,0,raw.Length);}
            settings.RememberPassword=true;settings.Save(path);var loaded=SharedSettings.Load(path);
            Check(loaded.Password==Password && loaded.ClientId==device,"remembered DPAPI login did not round trip");
            Check(loaded.Endpoint=="http://legacy.example:18741","transient tunnel endpoint replaced legacy address");
            Check(!Encoding.UTF8.GetString(File.ReadAllBytes(path)).Contains(Password),"plaintext password on disk");
        } finally{Directory.Delete(folder,true);}
    }
}
