package duo.speaker;

import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.security.*;
import java.util.*;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/** Minimal WebSocket client for the laptop app, plus finding the laptop when its address changes. */
final class Link implements Closeable {
    interface Handler { void text(String s); void audio(byte[] b); }

    static final class Refused extends IOException { Refused(String m) { super(m); } }

    private final Socket socket = new Socket();
    private final DataInputStream in;
    private final OutputStream out;
    private final Random random = new SecureRandom();

    Link(String host, int port, String key) throws IOException {
        try {
            socket.setTcpNoDelay(true);
            socket.setSoTimeout(15000);  // the laptop sends something at least every 10 s
            socket.connect(new InetSocketAddress(host, port), 3000);
            in = new DataInputStream(new BufferedInputStream(socket.getInputStream(), 65536));
            out = socket.getOutputStream();
            byte[] nonce = new byte[16];
            random.nextBytes(nonce);
            out.write(("GET /ws?k=" + URLEncoder.encode(key, "UTF-8") + " HTTP/1.1\r\nHost: " + host + ":" + port
                    + "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: "
                    + Base64.getEncoder().encodeToString(nonce) + "\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
            String status = line();
            for (String l = status; !l.isEmpty(); ) l = line();
            if (status.contains(" 403")) throw new Refused("pair again");
            if (!status.contains(" 101")) throw new IOException("unexpected reply: " + status);
        } catch (IOException | RuntimeException e) {
            socket.close();
            throw e;
        }
    }

    private String line() throws IOException {
        StringBuilder s = new StringBuilder();
        for (int c; (c = in.read()) != '\n'; ) {
            if (c < 0) throw new EOFException();
            if (c != '\r') s.append((char) c);
            if (s.length() > 8192) throw new IOException("header too long");
        }
        return s.toString();
    }

    /** Reads until the connection ends. */
    void run(Handler h) throws IOException {
        ByteArrayOutputStream whole = new ByteArrayOutputStream();
        int kind = 0;
        while (true) {
            int a = in.readUnsignedByte(), op = a & 15;
            long n = in.readUnsignedByte() & 127;
            if (n == 126) n = in.readUnsignedShort(); else if (n == 127) n = in.readLong();
            if (n < 0 || n > 1 << 20) throw new IOException("frame too large");
            byte[] b = new byte[(int) n];
            in.readFully(b);
            if (op == 8) return;
            if (op == 9) { frame(10, b); continue; }
            if (op == 10) continue;
            if (op != 0) { kind = op; whole.reset(); }
            if ((a & 128) == 0 || op == 0) {
                whole.write(b);
                if (whole.size() > 1 << 20) throw new IOException("message too large");
                if ((a & 128) == 0) continue;
                b = whole.toByteArray();
            }
            if (kind == 2) h.audio(b); else h.text(new String(b, StandardCharsets.UTF_8));
        }
    }

    void send(String s) throws IOException { frame(1, s.getBytes(StandardCharsets.UTF_8)); }

    private synchronized void frame(int op, byte[] b) throws IOException {
        byte[] mask = new byte[4];
        random.nextBytes(mask);
        ByteArrayOutputStream f = new ByteArrayOutputStream(b.length + 8);
        f.write(128 | op);
        if (b.length < 126) f.write(128 | b.length);
        else { f.write(128 | 126); f.write(b.length >> 8); f.write(b.length); }
        f.write(mask, 0, 4);
        for (int i = 0; i < b.length; i++) f.write(b[i] ^ mask[i & 3]);
        out.write(f.toByteArray());
    }

    @Override public void close() { try { socket.close(); } catch (IOException ignored) { } }

    /** Asks the WiFi network for our laptop. Only the laptop holding the pairing key can answer correctly. */
    static String find(int port, String key) {
        try (DatagramSocket s = new DatagramSocket()) {
            s.setBroadcast(true);
            s.setSoTimeout(700);
            byte[] nonce = new byte[16];
            new SecureRandom().nextBytes(nonce);
            ByteArrayOutputStream q = new ByteArrayOutputStream();
            q.write("DUO?".getBytes(StandardCharsets.US_ASCII));
            q.write(nonce);
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(key.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
            byte[] want = mac.doFinal(nonce);
            for (NetworkInterface n : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                if (!n.isUp() || n.isLoopback()) continue;
                for (InterfaceAddress a : n.getInterfaceAddresses())
                    if (a.getBroadcast() != null)
                        s.send(new DatagramPacket(q.toByteArray(), q.size(), a.getBroadcast(), port));
            }
            while (true) {
                DatagramPacket p = new DatagramPacket(new byte[64], 64);
                s.receive(p);
                if (MessageDigest.isEqual(want, Arrays.copyOf(p.getData(), p.getLength())))
                    return p.getAddress().getHostAddress();
            }
        } catch (IOException | GeneralSecurityException e) {
            return null;
        }
    }
}
