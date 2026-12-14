using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

// 本机测试替身；不联网、不写入密码或访问码。
class TunnelFixture {
    static int Main(string[] args) {
        if(args.Length==1 && args[0]=="--child"){Thread.Sleep(30000);return 0;}
        Console.InputEncoding=new UTF8Encoding(false);Console.OutputEncoding=new UTF8Encoding(false);
        if(String.Join(" ",args)!="--service sam2")return 9;
        var json=new JavaScriptSerializer();
        var value=json.Deserialize<Dictionary<string,object>>(Console.ReadLine());
        if(Convert.ToInt32(value["version"])!=1 || Convert.ToString(value["host"])!="other.example.org" ||
           Convert.ToInt32(value["port"])!=22 || Convert.ToString(value["client_id"])!="11111111111111111111111111111111" ||
           Convert.ToString(value["password"])!="fixture-密码-DO-NOT-LOG")return 10;
        string mode=Convert.ToString(value["username"]);
        if(mode=="secret-error") {
            Console.WriteLine(json.Serialize(new{version=1,type="error",message="bad "+value["password"]}));return 0;
        }
        if(mode=="invalid-json"){Console.WriteLine("{invalid");return 0;}
        if(mode=="silent"){Console.ReadLine();return 0;}
        if(mode=="stubborn") {
            using(var child=Process.Start(new ProcessStartInfo(Assembly.GetExecutingAssembly().Location,"--child"){UseShellExecute=false,CreateNoWindow=true}))
                File.WriteAllText(Assembly.GetExecutingAssembly().Location+".child.pid",child.Id.ToString());
        }
        Console.WriteLine(json.Serialize(new{version=1,type="ready",service="sam2",
            endpoint=mode=="foreign"?"http://evil.test:18741":"http://127.0.0.1:35891",
            access_code="fixture-device-access-code",owner="22222222222222222222222222222222",host_key_sha256="SHA256:test-public-fingerprint"}));
        Console.Out.Flush();
        if(mode=="disconnect") {
            Thread.Sleep(100);Console.WriteLine(json.Serialize(new{version=1,type="disconnect",message="连接中断，请重新登录。"}));Console.Out.Flush();
        }
        if(mode=="stubborn"){Thread.Sleep(30000);return 0;}
        string line=Console.ReadLine();
        if(line!=null && !line.Contains("stop"))return 11;
        return 0;
    }
}
