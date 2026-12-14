using System;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Security.Cryptography;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Collections.Generic;
using System.Net.Http;
using System.Net.Http.Headers;

namespace Sam2Shared {
    // WebView2 的 IStream.Stat 需要 Length，即使 HTTP 响应流本身不可寻址。
    public sealed class SharedResponseStream:Stream {
        readonly Stream inner;
        readonly HttpResponseMessage response;
        readonly long length;
        long position;
        public SharedResponseStream(Stream value,HttpResponseMessage owner){
            inner=value;response=owner;
            if(!owner.Content.Headers.ContentLength.HasValue)throw new IOException("入口响应缺少文件长度，请重试或联系维护者。");
            length=owner.Content.Headers.ContentLength.Value;
        }
        public override bool CanRead{get{return inner.CanRead;}}public override bool CanSeek{get{return false;}}public override bool CanWrite{get{return false;}}
        public override long Length{get{return length;}}public override long Position{get{return position;}set{Seek(value,SeekOrigin.Begin);}}
        public override int Read(byte[] buffer,int offset,int count){int n=inner.Read(buffer,offset,count);position+=n;if(n==0)response.Dispose();return n;}
        public override long Seek(long offset,SeekOrigin origin){if((origin==SeekOrigin.Current && offset==0)||(origin==SeekOrigin.Begin && offset==position))return position;throw new NotSupportedException();}
        public override void Flush(){}public override void SetLength(long value){throw new NotSupportedException();}public override void Write(byte[] buffer,int offset,int count){throw new NotSupportedException();}
        protected override void Dispose(bool disposing){if(disposing){inner.Dispose();response.Dispose();}base.Dispose(disposing);}
    }
    public sealed class SharedTransport:IDisposable {
        readonly SharedPolicy policy;
        readonly string code;
        readonly HttpClient http;
        public SharedTransport(SharedPolicy entry,string accessCode){
            policy=entry;if(String.IsNullOrWhiteSpace(accessCode) || accessCode.IndexOfAny(new[]{'\r','\n'})>=0)throw new ArgumentException("请输入本人访问码。");code=accessCode;
            http=new HttpClient(new HttpClientHandler{AllowAutoRedirect=false,UseProxy=false,UseCookies=false});http.Timeout=TimeSpan.FromMinutes(60);
        }
        public async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request,CancellationToken token){
            if(!policy.IsResource(request.RequestUri.AbsoluteUri))throw new ArgumentException("已阻止访问校园网入口之外的地址或未授权接口。");
            request.Headers.Authorization=new AuthenticationHeaderValue("Bearer",code);
            var response=await http.SendAsync(request,HttpCompletionOption.ResponseHeadersRead,token);
            if((int)response.StatusCode>=300 && (int)response.StatusCode<400 && response.StatusCode!=System.Net.HttpStatusCode.NotModified){response.Dispose();throw new IOException("入口返回重定向，客户端已阻止。请检查校园网入口地址。");}
            return response;
        }
        public void Dispose(){http.Dispose();}
    }
    public sealed class SharedPolicy {
        readonly Uri entry;
        public string Origin {get{return entry.GetLeftPart(UriPartial.Authority);}}
        const string Job=@"[0-9]{8}-[0-9]{6}-[0-9a-f]{8}";
        public SharedPolicy(string endpoint){
            Uri value;
            if(!Uri.TryCreate(endpoint,UriKind.Absolute,out value) || (value.Scheme!="http" && value.Scheme!="https") ||
                value.UserInfo!="" || value.AbsolutePath!="/" || value.Query!="" || value.Fragment!="")
                throw new ArgumentException("请输入校园网入口地址，例如 http://ssh.example.org:18741，不含用户名、路径或查询参数。");
            entry=value;
        }
        bool IsOrigin(string source,out Uri uri){
            return Uri.TryCreate(source,UriKind.Absolute,out uri) && uri.Scheme==entry.Scheme &&
                uri.Host==entry.Host && uri.Port==entry.Port && uri.UserInfo=="";
        }
        public bool IsWorkbench(string source){Uri uri;return IsOrigin(source,out uri) && uri.AbsolutePath=="/local/";}
        public bool IsResource(string source){
            Uri uri;if(!IsOrigin(source,out uri) || source.IndexOf('%')>=0 || source.IndexOf('\\')>=0)return false;
            return Regex.IsMatch(uri.AbsolutePath,@"\A(?:/local/(?:|health|load|prompt|export|reset|clear_prompt|tasks|cancel|session/[A-Za-z0-9_-]+|(?:frame|preview)/[A-Za-z0-9_-]+/[0-9]+|job/"+Job+@"|results/"+Job+@"/(?:masks\.zip|overlay\.mp4|overlay_[0-9]{5}\.jpg|metadata\.json))|/shared/(?:me|queue|cancel|operations/[0-9a-f]{32}))\z");
        }
        public Uri ResultUri(string path){
            if(path==null || !Regex.IsMatch(path,@"\A/local/results/"+Job+@"/(?:overlay\.mp4|masks\.zip)\z"))
                throw new ArgumentException("只能保存本人任务生成的叠加视频或蒙版 ZIP。");
            return new Uri(Origin+path);
        }
        public static void CheckHealth(string text){
            var h=new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(text);
            if(h==null || !h.ContainsKey("worker_ready") || !Convert.ToBoolean(h["worker_ready"]))
                throw new ArgumentException("GPU 服务暂未就绪或已离线。请稍后重试连接，无需在本机安装 Python、CUDA 或模型。");
            if(!h.ContainsKey("model") || Convert.ToString(h["model"])!="sam2.1_hiera_large" ||
                !h.ContainsKey("device") || !Convert.ToString(h["device"]).StartsWith("cuda:",StringComparison.Ordinal))
                throw new ArgumentException("入口当前未连接预期的 SAM 2.1 Large CUDA 服务，请稍后重试或联系维护者。");
        }
    }
    public sealed class SharedSettings {
        public string Endpoint="";
        public string AccessCode="";
        public string SSHHost="ssh.example.org";
        public int SSHPort=22;
        public string Username="researcher";
        public string Password="";
        public bool RememberPassword=false;
        public string ClientId=Guid.NewGuid().ToString("N");
        public string ComputerLabel="SAM2 desktop";
        Dictionary<string,object> preserved=new Dictionary<string,object>();
        static readonly byte[] Entropy=Encoding.UTF8.GetBytes("SAM2Shared.Settings.v1");
        public void Save(string path){
            var json=new JavaScriptSerializer();var values=new Dictionary<string,object>(preserved);
            foreach(var item in json.Deserialize<Dictionary<string,object>>(json.Serialize(this)))values[item.Key]=item.Value;
            values["Password"]=RememberPassword?Password:"";
            byte[] raw=Encoding.UTF8.GetBytes(json.Serialize(values));
            byte[] secure=ProtectedData.Protect(raw,Entropy,DataProtectionScope.CurrentUser);
            string dir=Path.GetDirectoryName(Path.GetFullPath(path));Directory.CreateDirectory(dir);
            string temp=path+"."+Guid.NewGuid().ToString("N")+".part";
            try{File.WriteAllBytes(temp,secure);if(File.Exists(path))File.Replace(temp,path,null);else File.Move(temp,path);}
            finally{if(File.Exists(temp))File.Delete(temp);Array.Clear(raw,0,raw.Length);}
        }
        public static SharedSettings Load(string path){
            if(!File.Exists(path))return new SharedSettings();
            byte[] raw=ProtectedData.Unprotect(File.ReadAllBytes(path),Entropy,DataProtectionScope.CurrentUser);
            try{
                var json=new JavaScriptSerializer();string text=Encoding.UTF8.GetString(raw);
                var settings=json.Deserialize<SharedSettings>(text);if(settings==null)throw new IOException("连接信息格式无效。");
                settings.preserved=json.Deserialize<Dictionary<string,object>>(text);
                if(!Regex.IsMatch(settings.ClientId??"",@"\A[0-9a-f]{32}\z"))settings.ClientId=Guid.NewGuid().ToString("N");
                if(!settings.RememberPassword)settings.Password="";
                return settings;
            }
            finally{Array.Clear(raw,0,raw.Length);}
        }
    }
    public static class SharedResultWriter {
        public static async Task WriteAsync(Stream input,string destination,CancellationToken token,long? expectedLength=null){
            destination=Path.GetFullPath(destination);string partial=destination+"."+Guid.NewGuid().ToString("N")+".part";
            try {
                long count=0;var buffer=new byte[256*1024];
                using(var output=new FileStream(partial,FileMode.CreateNew,FileAccess.Write,FileShare.None,buffer.Length,true)){
                    for(;;){int n=await input.ReadAsync(buffer,0,buffer.Length,token);if(n==0)break;await output.WriteAsync(buffer,0,n,token);count+=n;}
                    await output.FlushAsync(token);
                }
                token.ThrowIfCancellationRequested();
                if(count==0 || (expectedLength.HasValue && count!=expectedLength.Value))throw new IOException("下载数据不完整，原有文件未覆盖。请重试保存。");
                if(File.Exists(destination))File.Replace(partial,destination,null);else File.Move(partial,destination);
            } finally{if(File.Exists(partial))File.Delete(partial);}
        }
    }
}
