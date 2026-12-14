using System;
using System.IO;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Net;
using System.Net.Http;
using System.Net.Sockets;
using Sam2Shared;

class SharedChecks {
    static void Check(bool ok,string reason){if(!ok)throw new Exception(reason);}
    static void Reject(Action action){try{action();}catch(ArgumentException){return;}throw new Exception("Unsafe input accepted");}
    static int Main(){try{Run().GetAwaiter().GetResult();Console.WriteLine("ALL SHARED CHECKS PASSED");return 0;}catch(Exception e){Console.Error.WriteLine(e);return 1;}}
    static async Task Run(){
        var policy=new SharedPolicy("http://ssh.example.org:18741");
        Check(policy.IsWorkbench("http://ssh.example.org:18741/local/?session=abc"),"Workbench rejected");
        Check(policy.IsResource("http://ssh.example.org:18741/shared/me"),"Recovery rejected");
        foreach(string path in new[]{"/local/tasks","/local/cancel","/shared/queue","/shared/cancel"})Check(policy.IsResource(policy.Origin+path),"Queue endpoint rejected: "+path);
        foreach(string path in new[]{"/local/tasks/any","/local/cancel/any","/shared/queue/any","/shared/cancel/any","/shared/admin","/local/task"})Check(!policy.IsResource(policy.Origin+path),"Unknown endpoint accepted: "+path);
        Check(!policy.IsResource("http://evil.test/shared/cancel"),"Foreign cancel accepted");
        foreach(string url in new[]{"http://evil.test/local/","http://ssh.example.org:18741@evil.test/local/","https://ssh.example.org:18741/local/","file:///C:/secret","http://ssh.example.org:18741/worker/claim","http://ssh.example.org:18741/local/import"})Check(!policy.IsResource(url),"Unsafe resource accepted: "+url);
        foreach(string url in new[]{"http://ssh.example.org:18741/local/job/abc","http://ssh.example.org:18741/local/results/a/overlay.mp4","http://evil.test/local/"})Check(!policy.IsWorkbench(url),"Unsafe navigation accepted");
        Reject(()=>new SharedPolicy("http://user:pass@ssh.example.org:18741"));
        Reject(()=>new SharedPolicy("http://ssh.example.org:18741/path"));
        string result="/local/results/20260101-120000-abcdef01/overlay.mp4";
        Check(policy.ResultUri(result).Host=="ssh.example.org","Wrong result host");
        foreach(string path in new[]{"https://evil.test/overlay.mp4","//evil.test/x","/local/results/../overlay.mp4","/local/results/20260101-120000-abcdef01/%2e%2e/x","/local/results/20260101-120000-abcdef01/metadata.json",result+"?redirect=evil"})Reject(()=>policy.ResultUri(path));
        SharedPolicy.CheckHealth("{\"worker_ready\":true,\"model\":\"sam2.1_hiera_large\",\"device\":\"cuda:0\"}");
        Reject(()=>SharedPolicy.CheckHealth("{\"worker_ready\":false}"));
        using(var reply=new HttpResponseMessage(HttpStatusCode.OK)){
            var source=new NonSeekStream(new byte[]{1,2,3});reply.Content=new StreamContent(source);reply.Content.Headers.ContentLength=3;
            using(var stream=new SharedResponseStream(source,reply)){
                Check(stream.Length==3 && stream.Position==0,"WebView stream stat is not available");
                var buffer=new byte[2];Check(stream.Read(buffer,0,2)==2 && stream.Position==2,"Response did not stream incrementally");
            }
        }
        var probe=new TcpListener(IPAddress.Loopback,0);probe.Start();int port=((IPEndPoint)probe.LocalEndpoint).Port;probe.Stop();
        string origin="http://127.0.0.1:"+port;
        using(var listener=new HttpListener()){
            listener.Prefixes.Add(origin+"/");listener.Start();
            var receive=Task.Run(async()=>{var request=await listener.GetContextAsync();Check(request.Request.Headers["Authorization"]=="Bearer test-token","Missing or wrong scoped token");request.Response.StatusCode=302;request.Response.RedirectLocation="http://evil.test/";request.Response.Close();});
            using(var transport=new SharedTransport(new SharedPolicy(origin),"test-token")){
                bool blocked=false;try{using(var request=new HttpRequestMessage(HttpMethod.Get,origin+"/local/health"))await transport.SendAsync(request,CancellationToken.None);}catch(IOException){blocked=true;}Check(blocked,"Redirect accepted");
                bool foreign=false;try{using(var request=new HttpRequestMessage(HttpMethod.Get,"http://evil.test/local/health"))await transport.SendAsync(request,CancellationToken.None);}catch(ArgumentException){foreign=true;}Check(foreign,"Foreign request accepted");
            }
            await receive;
        }
        string dir=Path.Combine(Path.GetTempPath(),"sam2-shared-tests-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(dir);
        try {
            string settings=Path.Combine(dir,"settings.bin");
            var config=new SharedSettings{Endpoint=policy.Origin,AccessCode="test-only-access-code"};config.Save(settings);
            Check(!Encoding.UTF8.GetString(File.ReadAllBytes(settings)).Contains(config.AccessCode),"Plaintext credential");
            var loaded=SharedSettings.Load(settings);Check(loaded.AccessCode==config.AccessCode && loaded.Endpoint==config.Endpoint,"DPAPI round trip");
            string destination=Path.Combine(dir,"result.mp4");File.WriteAllText(destination,"original");
            try{await SharedResultWriter.WriteAsync(new MemoryStream(new byte[]{1,2}),destination,CancellationToken.None,3);}catch(IOException){}
            Check(File.ReadAllText(destination)=="original","Partial save damaged original");
            Check(Directory.GetFiles(dir,"*.part").Length==0,"Leaked partial file");
            await SharedResultWriter.WriteAsync(new MemoryStream(new byte[]{1,2,3}),destination,CancellationToken.None,3);
            Check(File.ReadAllBytes(destination).Length==3,"Complete save failed");
        } finally{Directory.Delete(dir,true);}
    }
    sealed class NonSeekStream:MemoryStream {
        public NonSeekStream(byte[] value):base(value){}
        public override bool CanSeek{get{return false;}}
        public override long Length{get{throw new NotSupportedException();}}
        public override long Position{get{throw new NotSupportedException();}set{throw new NotSupportedException();}}
    }
}
