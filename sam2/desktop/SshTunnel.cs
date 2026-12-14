using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace Sam2Shared {
    public sealed class TunnelReady {
        public string Endpoint,AccessCode,Owner,HostKeySha256;
    }
    public sealed class ServiceTunnelClient:IDisposable {
        readonly string executable;
        readonly int startupTimeout,stopTimeout;
        readonly object sync=new object();
        readonly SemaphoreSlim stopGate=new SemaphoreSlim(1,1);
        readonly TaskCompletionSource<TunnelReady> first=new TaskCompletionSource<TunnelReady>();
        Process process;
        Task outputTask,errorTask;
        StreamWriter input;
        OwnedProcessTree owned;
        string password,accessCode;
        int started,stopping,processId;
        public int ProcessId{get{return processId;}}
        public event Action<string> Disconnected;
        public ServiceTunnelClient(string helperPath,int startupTimeoutMilliseconds=90000,int stopTimeoutMilliseconds=2000){
            executable=Path.GetFullPath(helperPath);startupTimeout=startupTimeoutMilliseconds;stopTimeout=stopTimeoutMilliseconds;
        }
        public async Task<TunnelReady> StartAsync(string host,int port,string username,string secret,string clientId,string label,CancellationToken token){
            if(Interlocked.CompareExchange(ref started,1,0)!=0)throw new InvalidOperationException("本连接已启动，请先断开后重新登录。");
            Exception failure=null;
            try {
                token.ThrowIfCancellationRequested();
                if(Uri.CheckHostName(host)==UriHostNameType.Unknown || port!=22 || !Regex.IsMatch(username??"",@"\A[A-Za-z0-9._-]{1,64}\z") ||
                   String.IsNullOrEmpty(secret) || secret.Length>512 || (label!=null && label.Length>80) || !Regex.IsMatch(clientId??"",@"\A[0-9a-f]{32}\z"))
                    throw new IOException("请检查服务器、用户名和密码后重新登录。");
                password=secret;
                var info=new ProcessStartInfo(executable,"--service sam2"){
                    UseShellExecute=false,CreateNoWindow=true,RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,
                    StandardOutputEncoding=new UTF8Encoding(false),StandardErrorEncoding=new UTF8Encoding(false),WorkingDirectory=Path.GetDirectoryName(executable)};
                lock(sync){
                    if(stopping!=0)throw new OperationCanceledException();
                    process=Process.Start(info);processId=process.Id;owned=new OwnedProcessTree(process);
                    input=new StreamWriter(process.StandardInput.BaseStream,new UTF8Encoding(false)){AutoFlush=true};
                    var initial=new JavaScriptSerializer().Serialize(new{version=1,host=host,port=port,username=username,password=secret,client_id=clientId,label=label??""});
                    input.WriteLine(initial);
                }
                outputTask=Task.Run((Func<Task>)ReadOutput);
                errorTask=Task.Run((Func<Task>)DrainError);
                var cancelled=Task.Delay(Timeout.Infinite,token);
                var completed=await Task.WhenAny(first.Task,Task.Delay(startupTimeout),cancelled).ConfigureAwait(false);
                if(completed!=first.Task){token.ThrowIfCancellationRequested();throw new IOException("登录等待超时，请检查网络后重试。");}
                token.ThrowIfCancellationRequested();return await first.Task.ConfigureAwait(false);
            } catch(OperationCanceledException error){failure=error;}
            catch(IOException error){failure=error;}
            catch{failure=new IOException("无法建立服务器连接，请检查网络和登录信息后重试。");}
            await StopAsync().ConfigureAwait(false);throw failure;
        }
        async Task DrainError(){try{var buffer=new char[2048];while(await process.StandardError.ReadAsync(buffer,0,buffer.Length).ConfigureAwait(false)>0){}}catch{}}
        async Task ReadOutput(){
            bool ready=false;
            try {
                for(;;){
                    string line=await process.StandardOutput.ReadLineAsync().ConfigureAwait(false);
                    if(line==null || line.Length>65536)throw new IOException();
                    Dictionary<string,object> value;
                    try{value=new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(line);}catch{throw new IOException();}
                    if(value==null || !value.ContainsKey("version") || Convert.ToInt32(value["version"])!=1 || !value.ContainsKey("type"))throw new IOException();
                    string type=Convert.ToString(value["type"]);
                    if(!ready){
                        if(type=="error")throw new IOException(SafeMessage(value.ContainsKey("message")?Convert.ToString(value["message"]):null));
                        if(type!="ready")throw new IOException();
                        var result=ParseReady(value);accessCode=result.AccessCode;ready=true;first.TrySetResult(result);
                    }else if(type=="disconnect"){
                        Notify(SafeMessage(value.ContainsKey("message")?Convert.ToString(value["message"]):null));return;
                    }else throw new IOException();
                }
            }catch(Exception error){
                string message=error is IOException && !String.IsNullOrEmpty(error.Message) && error.Message!="I/O error occurred."?SafeMessage(error.Message):"服务器连接已中断，请重新登录。";
                first.TrySetException(new IOException(message));if(ready)Notify(message);
            }
        }
        static TunnelReady ParseReady(Dictionary<string,object> value){
            foreach(string name in new[]{"service","endpoint","access_code","owner","host_key_sha256"})if(!value.ContainsKey(name))throw new IOException("登录响应不完整，请联系维护者。");
            Uri endpoint;string address=Convert.ToString(value["endpoint"]),code=Convert.ToString(value["access_code"]),owner=Convert.ToString(value["owner"]),fingerprint=Convert.ToString(value["host_key_sha256"]);
            if(Convert.ToString(value["service"])!="sam2" || !Uri.TryCreate(address,UriKind.Absolute,out endpoint) || endpoint.Scheme!="http" || endpoint.Host!="127.0.0.1" ||
               endpoint.Port<1 || endpoint.UserInfo!="" || endpoint.AbsolutePath!="/" || endpoint.Query!="" || endpoint.Fragment!="" ||
               String.IsNullOrWhiteSpace(code) || code.Length>4096 || code.IndexOfAny(new[]{'\r','\n'})>=0 ||
               !Regex.IsMatch(owner??"",@"\A[0-9a-f]{32}\z") || String.IsNullOrWhiteSpace(fingerprint) || fingerprint.Length>128 || fingerprint.IndexOfAny(new[]{'\r','\n'})>=0)
                throw new IOException("登录响应未通过本机连接检查，请联系维护者。");
            return new TunnelReady{Endpoint=endpoint.GetLeftPart(UriPartial.Authority),AccessCode=code,Owner=owner,HostKeySha256=fingerprint};
        }
        string SafeMessage(string message){
            if(String.IsNullOrWhiteSpace(message) || message.Length>400 || message.IndexOfAny(new[]{'\r','\n','\0'})>=0 ||
               (!String.IsNullOrEmpty(password) && message.Contains(password)) || (!String.IsNullOrEmpty(accessCode) && message.Contains(accessCode)))
                return "服务器登录或连接未完成，请检查网络和登录信息后重试。";
            return message;
        }
        void Notify(string message){if(stopping!=0)return;var callback=Disconnected;if(callback!=null)try{callback(message);}catch{}}
        public Task StopAsync(){return Task.Run((Action)Stop);}
        void Stop(){
            stopGate.Wait();
            try {
                Interlocked.Exchange(ref stopping,1);
                lock(sync){
                    if(process==null)return;
                    if(owned!=null)owned.Capture();
                    try{if(input!=null){input.WriteLine("{\"type\":\"stop\"}");input.Dispose();input=null;}}catch{}
                    try{process.WaitForExit(stopTimeout);}catch(InvalidOperationException){}
                    // 快速退出先由 stdin stop/EOF 完成；超时仅清理持有原生句柄核验过的自身子进程树。
                    if(owned!=null){owned.Capture();owned.TerminateOwned();owned.Dispose();owned=null;}
                    try{process.WaitForExit(1500);}catch{}
                    foreach(var task in new[]{outputTask,errorTask})if(task!=null)try{task.Wait(500);}catch{}
                    process.Dispose();process=null;password=null;accessCode=null;
                }
            }finally{stopGate.Release();}
        }
        public void Dispose(){Stop();}
    }

    // 保留每个进程的原生句柄与创建时间，防止 PID 重用后误伤其他应用；兼容 onefile bootloader。
    sealed class OwnedProcessTree:IDisposable {
        [StructLayout(LayoutKind.Sequential)]struct FileTime{public uint Low,High;public long Value{get{return ((long)High<<32)|Low;}}}
        [StructLayout(LayoutKind.Sequential,CharSet=CharSet.Unicode)]struct Entry {
            public uint Size,Usage,Pid;public UIntPtr Heap;public uint Module,Threads,Parent;public int Priority;public uint Flags;
            [MarshalAs(UnmanagedType.ByValTStr,SizeConst=260)]public string Name;
        }
        sealed class Held {public IntPtr Handle;public long Created;}
        readonly Dictionary<int,Held> handles=new Dictionary<int,Held>();
        [DllImport("kernel32",SetLastError=true)]static extern IntPtr GetCurrentProcess();
        [DllImport("kernel32",SetLastError=true)]static extern bool DuplicateHandle(IntPtr source,IntPtr handle,IntPtr target,out IntPtr copy,uint access,bool inherit,uint options);
        [DllImport("kernel32",SetLastError=true)]static extern IntPtr OpenProcess(uint access,bool inherit,int pid);
        [DllImport("kernel32",SetLastError=true)]static extern bool GetProcessTimes(IntPtr handle,out FileTime created,out FileTime exited,out FileTime kernel,out FileTime user);
        [DllImport("kernel32",SetLastError=true)]static extern bool GetExitCodeProcess(IntPtr handle,out uint code);
        [DllImport("kernel32",SetLastError=true)]static extern bool TerminateProcess(IntPtr handle,uint code);
        [DllImport("kernel32",SetLastError=true)]static extern bool CloseHandle(IntPtr handle);
        [DllImport("kernel32",SetLastError=true)]static extern IntPtr CreateToolhelp32Snapshot(uint flags,uint pid);
        [DllImport("kernel32",CharSet=CharSet.Unicode,SetLastError=true)]static extern bool Process32FirstW(IntPtr snapshot,ref Entry entry);
        [DllImport("kernel32",CharSet=CharSet.Unicode,SetLastError=true)]static extern bool Process32NextW(IntPtr snapshot,ref Entry entry);
        public OwnedProcessTree(Process process){
            IntPtr copy;FileTime created,exited,kernel,user;
            if(!DuplicateHandle(GetCurrentProcess(),process.Handle,GetCurrentProcess(),out copy,0,false,2))throw new IOException("无法核验本机连接进程。");
            if(!GetProcessTimes(copy,out created,out exited,out kernel,out user)){CloseHandle(copy);throw new IOException("无法核验本机连接进程。");}
            handles.Add(process.Id,new Held{Handle=copy,Created=created.Value});
        }
        public void Capture(){
            IntPtr snapshot=CreateToolhelp32Snapshot(2,0);if(snapshot==new IntPtr(-1))return;
            try {
                var entries=new List<Entry>();var entry=new Entry{Size=(uint)Marshal.SizeOf(typeof(Entry))};
                if(Process32FirstW(snapshot,ref entry))do{entries.Add(entry);}while(Process32NextW(snapshot,ref entry));
                bool added;
                do {
                    added=false;
                    foreach(var item in entries){
                        Held parent;if(handles.ContainsKey((int)item.Pid) || !handles.TryGetValue((int)item.Parent,out parent))continue;
                        FileTime pc,pe,pk,pu,created,exited,kernel,user;
                        if(!GetProcessTimes(parent.Handle,out pc,out pe,out pk,out pu))continue;
                        IntPtr child=OpenProcess(0x1000|0x100000|1,false,(int)item.Pid);if(child==IntPtr.Zero)continue;
                        if(GetProcessTimes(child,out created,out exited,out kernel,out user) && created.Value>=parent.Created && (pe.Value==0 || created.Value<=pe.Value)){
                            handles.Add((int)item.Pid,new Held{Handle=child,Created=created.Value});added=true;
                        }else CloseHandle(child);
                    }
                }while(added);
            }finally{CloseHandle(snapshot);}
        }
        public void TerminateOwned(){foreach(var value in handles.Values){uint code;if(GetExitCodeProcess(value.Handle,out code) && code==259)TerminateProcess(value.Handle,1);}}
        public void Dispose(){foreach(var value in handles.Values)CloseHandle(value.Handle);handles.Clear();}
    }
}
