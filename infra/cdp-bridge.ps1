# Encaminha o CDP do Chrome (127.0.0.1:9222) apenas para o adaptador virtual
# do WSL/Rancher Desktop, que é a única interface necessária para o ad-producer.
#
# O Chrome não autentica o CDP. O listener escuta somente no IPv4 do adaptador
# virtual (nunca 0.0.0.0) e aceita apenas Loopback + sub-rede exata (IP/prefixo)
# desse adaptador virtual, recusando tráfego de LAN/Wi-Fi comum.
#
# Como conferir o adaptador e a sub-rede permitidos no host:
#   Get-NetIPAddress -AddressFamily IPv4 |
#     Where-Object { $_.InterfaceAlias -like 'vEthernet (WSL*' -or $_.InterfaceAlias -like '*Rancher*' } |
#     Format-Table InterfaceAlias, IPAddress, PrefixLength
#
# Como interromper ou reverter:
#   Encerre o processo PowerShell desta ponte (Ctrl+C ou Stop-Process) ou execute
#   `git checkout -- infra/cdp-bridge.ps1` para restaurar a versão anterior.
$ErrorActionPreference = 'Stop'

$adaptador = (
    Get-NetIPAddress -InterfaceAlias 'vEthernet (WSL)' -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Select-Object -First 1
)
if (-not $adaptador) {
    $adaptador = (
        Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object {
                $_.InterfaceAlias -like 'vEthernet (WSL*' -or $_.InterfaceAlias -like '*Rancher*'
            } |
            Select-Object -First 1
    )
}
if (-not $adaptador -or -not $adaptador.IPAddress) {
    throw 'Adaptador virtual WSL/Rancher não encontrado. Abra o Rancher Desktop e tente de novo.'
}

$listenIp = [string]$adaptador.IPAddress
$prefixLength = [int]$adaptador.PrefixLength
if ($prefixLength -lt 8 -or $prefixLength -gt 32) {
    throw "PrefixLength inválido ($prefixLength) no adaptador '$($adaptador.InterfaceAlias)'."
}

Add-Type -TypeDefinition @"
using System;
using System.Net;
using System.Net.Sockets;
using System.Threading;

public static class CdpBridge {
    public static void Run(string listenIp, int prefixLength, int port) {
        if (prefixLength < 8 || prefixLength > 32) {
            throw new ArgumentOutOfRangeException("prefixLength", "Prefixo IPv4 fora do intervalo seguro (8..32).");
        }
        var enderecoEscuta = IPAddress.Parse(listenIp);
        if (enderecoEscuta.AddressFamily != AddressFamily.InterNetwork) {
            throw new ArgumentException("A ponte CDP exige endereço IPv4 do adaptador virtual WSL/Rancher.");
        }
        var redeWsl = enderecoEscuta.GetAddressBytes();
        var listener = new TcpListener(enderecoEscuta, port);
        listener.Start();
        Console.WriteLine(
            "CDP bridge " + listenIp + ":" + port + " -> 127.0.0.1:" + port +
            " (origem restrita a " + listenIp + "/" + prefixLength + " e loopback)"
        );
        while (true) {
            var client = listener.AcceptTcpClient();
            ThreadPool.QueueUserWorkItem(_ => Handle(client, redeWsl, prefixLength, port));
        }
    }

    static bool NaRede(IPAddress ip, byte[] rede, int prefixo) {
        if (ip.AddressFamily != AddressFamily.InterNetwork) return false;
        var bytes = ip.GetAddressBytes();
        int inteiros = prefixo / 8;
        int resto = prefixo % 8;
        for (int i = 0; i < inteiros; i++) {
            if (bytes[i] != rede[i]) return false;
        }
        if (resto == 0) return true;
        int mascara = (byte)(0xFF << (8 - resto));
        return (bytes[inteiros] & mascara) == (rede[inteiros] & mascara);
    }

    static bool OrigemPermitida(TcpClient client, byte[] redeWsl, int prefixoWsl) {
        var remoto = ((IPEndPoint)client.Client.RemoteEndPoint).Address;
        if (IPAddress.IsLoopback(remoto)) return true;
        return NaRede(remoto, redeWsl, prefixoWsl);
    }

    static void Handle(TcpClient client, byte[] redeWsl, int prefixoWsl, int port) {
        if (!OrigemPermitida(client, redeWsl, prefixoWsl)) {
            Console.WriteLine("CDP bridge recusou origem fora da sub-rede virtual do WSL/Rancher.");
            try { client.Close(); } catch { }
            return;
        }
        TcpClient upstream = null;
        try {
            upstream = new TcpClient();
            upstream.Connect(IPAddress.Loopback, port);
            var left = client.GetStream();
            var right = upstream.GetStream();
            var toUpstream = new Thread(() => Pump(left, right));
            var toClient = new Thread(() => Pump(right, left));
            toUpstream.IsBackground = true;
            toClient.IsBackground = true;
            toUpstream.Start();
            toClient.Start();
            toUpstream.Join();
            toClient.Join();
        } catch (Exception ex) {
            Console.WriteLine(ex.Message);
        } finally {
            try { client.Close(); } catch { }
            if (upstream != null) {
                try { upstream.Close(); } catch { }
            }
        }
    }

    static void Pump(NetworkStream source, NetworkStream destination) {
        var buffer = new byte[16384];
        try {
            int read;
            while ((read = source.Read(buffer, 0, buffer.Length)) > 0) {
                destination.Write(buffer, 0, read);
            }
        } catch { }
        try { destination.Close(); } catch { }
    }
}
"@

Write-Output "CDP_BRIDGE_IP=$listenIp"
[CdpBridge]::Run($listenIp, $prefixLength, 9222)
