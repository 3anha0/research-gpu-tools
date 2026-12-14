using System;
using System.IO;
using System.Text;
using System.Collections.Generic;
using System.Security.Cryptography;
using System.Net;
using System.Net.Http;
using System.Net.Sockets;
using System.Threading;
using System.Threading.Tasks;
using Sam2Shared;

class SharedUploadTests {
    static void Check(bool ok,string msg){if(!ok)throw new Exception(msg);}
    static string Hash(byte[] bytes){using(var s=SHA256.Create())return BitConverter.ToString(s.ComputeHash(bytes)).Replace("-","").ToLowerInvariant();}
    static int Main(){try{Run().GetAwaiter().GetResult();Console.WriteLine("NATIVE UPLOAD CHECKS PASSED");return 0;}catch(Exception e){Console.Error.WriteLine(e);return 1;}}
    static async Task Run(){
        string dir=Path.Combine(Path.GetTempPath(),"sam2-upload-"+Guid.NewGuid().ToString("N"));Directory.CreateDirectory(dir);
        try{
            string file=Path.Combine(dir,"sample.mp4");var bytes=new byte[2*1024*1024+37];new Random(42).NextBytes(bytes);
            Array.Copy(Encoding.ASCII.GetBytes("MOOV-END-INDEX"),0,bytes,bytes.Length-14,14);File.WriteAllBytes(file,bytes);
            var chosen=new SharedUploadSelection(file);
            var probe=new TcpListener(IPAddress.Loopback,0);probe.Start();int port=((IPEndPoint)probe.LocalEndpoint).Port;probe.Stop();
            string origin="http://127.0.0.1:"+port;
            using(var listener=new HttpListener()){
                listener.Prefixes.Add(origin+"/");listener.Start();
                var receive=Task.Run(async()=>{
                    var r=await listener.GetContextAsync();Check(r.Request.Headers["Authorization"]=="Bearer test-token","wrong token");
                    byte[] body;using(var m=new MemoryStream()){r.Request.InputStream.CopyTo(m);body=m.ToArray();}
                    Check(body.LongLength>bytes.LongLength,"binary file missing from multipart");
                    string all=Encoding.ASCII.GetString(body),boundary=r.Request.ContentType.Split(new[]{"boundary="},StringSplitOptions.None)[1].Trim('"');
                    int header=all.IndexOf("filename=",StringComparison.Ordinal);Check(header>=0,"file header absent");
                    int start=all.IndexOf("\r\n\r\n",header,StringComparison.Ordinal)+4;
                    int end=all.IndexOf("\r\n--"+boundary,start,StringComparison.Ordinal);
                    byte[] actual=new byte[end-start];Buffer.BlockCopy(body,start,actual,0,actual.Length);
                    Check(Hash(actual)==Hash(bytes),"source bytes or tail index damaged");
                    Check(all.Contains(Hash(bytes)),"source SHA256 not included");Check(all.Contains(bytes.Length.ToString()),"source length missing");
                    r.Response.StatusCode=202;byte[] json=Encoding.UTF8.GetBytes("{\"operation\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\"}");
                    r.Response.ContentLength64=json.Length;r.Response.OutputStream.Write(json,0,json.Length);r.Response.Close();
                });
                using(var transport=new SharedTransport(new SharedPolicy(origin),"test-token"))
                using(var content=await chosen.OpenContentAsync(new Dictionary<string,object>{{"seconds",1},{"start",0},{"max_side",720},{"processing_fps",1}},CancellationToken.None))
                using(var request=new HttpRequestMessage(HttpMethod.Post,origin+"/local/load")){
                    request.Content=content;using(var response=await transport.SendAsync(request,CancellationToken.None))Check((int)response.StatusCode==202,"upload not accepted");
                }
                await receive;
            }
            File.WriteAllBytes(file,new byte[]{1,2});
            bool changed=false;try{using(var content=await chosen.OpenContentAsync(new Dictionary<string,object>(),CancellationToken.None)){} }catch(IOException){changed=true;}
            Check(changed,"changed selected file should require selection again");
        }finally{Directory.Delete(dir,true);}
    }
}
