mod geometry;
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::thread;

#[derive(Clone, Debug)]
struct Segment { a: [f64; 2], b: [f64; 2], net: String }

fn tokens(s: &str) -> Result<Vec<String>, String> {
    let mut out = Vec::new();
    let mut it = s.chars().peekable();
    while let Some(c) = it.next() {
        if c.is_whitespace() { continue; }
        if c == '(' || c == ')' { out.push(c.to_string()); }
        else if c == '"' {
            let mut v = String::new();
            let mut closed = false;
            while let Some(c) = it.next() {
                if c == '"' { closed = true; break; }
                if c == '\\' { if let Some(n) = it.next() { v.push(n); } }
                else { v.push(c); }
            }
            if !closed { return Err("Unterminated quoted string".into()); }
            out.push(v);
        } else {
            let mut v = c.to_string();
            while let Some(&n) = it.peek() {
                if n.is_whitespace() || n == '(' || n == ')' { break; }
                v.push(it.next().unwrap());
            }
            out.push(v);
        }
    }
    Ok(out)
}
fn prop<'a>(t: &'a [String], key: &str) -> Option<&'a str> {
    t.windows(3).find(|w| w[0] == "(" && w[1] == key).map(|w| w[2].as_str())
}
fn point(t: &[String], key: &str) -> Option<[f64; 2]> {
    t.windows(4).find(|w| w[0] == "(" && w[1] == key).and_then(|w| Some([w[2].parse().ok()?, w[3].parse().ok()?]))
}
fn parse(s: &str) -> Result<Vec<Segment>, String> {
    let t = tokens(s)?;
    if t.len() < 2 || t[0] != "(" || t[1] != "kicad_pcb" { return Err("Expected a KiCad PCB file".into()); }
    let mut names = std::collections::HashMap::new();
    let mut segments = Vec::new();
    let mut i = 0;
    while i + 1 < t.len() {
        if t[i] != "(" { i += 1; continue; }
        let mut depth = 1i32;
        let mut j = i + 1;
        while j < t.len() && depth > 0 {
            if t[j] == "(" { depth += 1; } else if t[j] == ")" { depth -= 1; }
            j += 1;
        }
        if depth != 0 { return Err("Unbalanced PCB parentheses".into()); }
        // Inspect only direct children of the board.
        if i == 0 { i = 2; continue; }
        if j < i+3 { i=j; continue; }
        let v = &t[i+2..j-1];
        if t[i+1] == "net" && v.len() >= 2 { names.insert(v[0].clone(), v[1].clone()); }
        if t[i+1] == "segment" {
            if let (Some(a), Some(b), Some(net)) = (point(v,"start"),point(v,"end"),prop(v,"net")) {
                if a.iter().chain(b.iter()).all(|x| x.is_finite() && x.abs() < 1e7) && a != b {
                    segments.push(Segment { a, b, net: net.into() });
                }
            }
        }
        i = j;
    }
    if segments.is_empty() { return Err("No supported straight track segments found".into()); }
    for s in &mut segments { if let Some(n) = names.get(&s.net) { if !n.is_empty() { s.net = n.clone(); } } }
    Ok(segments)
}
fn same(a: [f64;2], b: [f64;2]) -> bool { (a[0]-b[0]).hypot(a[1]-b[1]) < 1e-6 }
fn orient(mut s: Vec<Segment>) -> (Vec<Segment>, usize) {
    for x in &mut s { if x.a[0].total_cmp(&x.b[0]).then(x.a[1].total_cmp(&x.b[1])).is_gt() { std::mem::swap(&mut x.a,&mut x.b); } }
    s.sort_by(|a,b| a.a[0].total_cmp(&b.a[0]).then(a.a[1].total_cmp(&b.a[1])).then(a.b[0].total_cmp(&b.b[0])).then(a.b[1].total_cmp(&b.b[1])));
    let mut ordered = Vec::new();
    let mut paths = 0;
    while !s.is_empty() {
        let start = s.iter().enumerate().find_map(|(i,x)| {
            let count = |p| s.iter().filter(|y| same(y.a,p) || same(y.b,p)).count();
            if count(x.a) == 1 { Some((i,false)) } else if count(x.b) == 1 { Some((i,true)) } else { None }
        }).unwrap_or((0,false));
        let mut x = s.remove(start.0);
        if start.1 { std::mem::swap(&mut x.a,&mut x.b); }
        paths += 1;
        loop {
            let end = x.b;
            ordered.push(x);
            if let Some(i) = s.iter().position(|y| same(y.a,end) || same(y.b,end)) {
                x = s.remove(i);
                if same(x.b,end) { std::mem::swap(&mut x.a,&mut x.b); }
            } else { break; }
        }
    }
    (ordered,paths)
}
// Exact finite straight filament field, with coordinates in mm and current in A.
// Integrating dl x r / |r|^3 gives tesla; 1e-7 * 1e3 * 1e6 = 100.
fn field(s: &Segment, x: f64, y: f64, z: f64, amps: f64) -> [f64;3] {
    let dx = s.b[0]-s.a[0]; let dy = s.b[1]-s.a[1];
    let len = dx.hypot(dy);
    let ux = dx/len; let uy = dy/len;
    let rx = x-s.a[0]; let ry = y-s.a[1];
    let t = rx*ux + ry*uy;
    let px = rx-t*ux; let py = ry-t*uy;
    let rho2 = px*px + py*py + z*z;
    let factor = 100.0*amps/rho2 * (t/(rho2+t*t).sqrt() - (t-len)/(rho2+(t-len)*(t-len)).sqrt());
    [uy*z*factor, -ux*z*factor, (ux*py-uy*px)*factor]
}
fn esc(s: &str) -> String {
    let mut out = String::from("\"");
    for c in s.chars() {
        match c { '"' => out.push_str("\\\""), '\\' => out.push_str("\\\\"), '\n' => out.push_str("\\n"), '\r' => out.push_str("\\r"), '\t' => out.push_str("\\t"), c if c < ' ' => (), _ => out.push(c) }
    }
    out.push('"'); out
}
fn scan(body: &str, net: &str, amps: f64, height: f64) -> Result<String,String> {
    if !amps.is_finite() || amps.abs()>1000.0 || !height.is_finite() || !(0.05..=100.0).contains(&height) { return Err("Invalid current or probe height".into()); }
    let all = parse(body)?;
    let mut nets: Vec<_> = all.iter().map(|s| s.net.clone()).collect();
    nets.sort(); nets.dedup();
    let selected = if net.is_empty() { nets[0].clone() } else { net.to_owned() };
    let chosen: Vec<_> = all.into_iter().filter(|s| s.net == selected).collect();
    if chosen.is_empty() { return Err("Selected net has no straight tracks".into()); }
    if chosen.len()>3000 { return Err("Selected net exceeds 3000 segments".into()); }
    let (segs,paths) = orient(chosen);
    if segs.len()>3000 { return Err("Selected net exceeds 3000 segments".into()); }
    let mut lo = [f64::INFINITY;2]; let mut hi = [f64::NEG_INFINITY;2];
    for s in &segs { for p in [s.a,s.b] { for k in 0..2 { lo[k]=lo[k].min(p[k]); hi[k]=hi[k].max(p[k]); } } }
    let span = (hi[0]-lo[0]).max(hi[1]-lo[1]).max(4.0);
    let pad = (span*0.13).max(height*1.5);
    for k in 0..2 { lo[k]-=pad; hi[k]+=pad; }
    let w = 180usize; let h = 120usize;
    let mut vals = Vec::with_capacity(w*h); let mut peak = 0.0f64;
    for j in 0..h { for i in 0..w {
        let x=lo[0]+(hi[0]-lo[0])*i as f64/(w-1) as f64;
        let y=lo[1]+(hi[1]-lo[1])*j as f64/(h-1) as f64;
        let mut b=[0.0;3];
        for s in &segs { let f=field(s,x,y,height,amps); for k in 0..3 { b[k]+=f[k]; } }
        let mag=b[0].hypot(b[1]).hypot(b[2]); peak=peak.max(mag); vals.push(mag);
    } }
    let open = segs.iter().filter(|s| {
        let degree = |p| segs.iter().filter(|q| same(q.a,p)||same(q.b,p)).count();
        degree(s.a)==1 || degree(s.b)==1
    }).count();
    let ns = nets.iter().map(|s| esc(s)).collect::<Vec<_>>().join(",");
    let ss = segs.iter().map(|s| format!("[{},{},{},{}]",s.a[0],s.a[1],s.b[0],s.b[1])).collect::<Vec<_>>().join(",");
    let vs = vals.iter().map(|v| format!("{v:.3}")).collect::<Vec<_>>().join(",");
    Ok(format!("{{\"nets\":[{ns}],\"net\":{},\"bounds\":[{},{},{},{}],\"width\":{w},\"height\":{h},\"peak\":{peak:.3},\"paths\":{paths},\"open\":{open},\"segments\":[{ss}],\"values\":[{vs}]}}",esc(&selected),lo[0],lo[1],hi[0],hi[1]))
}
fn serve(mut stream: TcpStream, session: Option<&str>) {
    let _ = stream.set_read_timeout(Some(std::time::Duration::from_secs(10)));
    let mut buf = Vec::new(); let mut tmp=[0u8;8192]; let mut end=None;
    loop {
        match stream.read(&mut tmp) { Ok(0)|Err(_) => return, Ok(n) => buf.extend_from_slice(&tmp[..n]) }
        if end.is_none() { end=buf.windows(4).position(|w| w==b"\r\n\r\n").map(|x| x+4); }
        if let Some(e)=end {
            let headers=String::from_utf8_lossy(&buf[..e]);
            let len=headers.lines().find_map(|l| l.to_ascii_lowercase().strip_prefix("content-length:").and_then(|v| v.trim().parse::<usize>().ok())).unwrap_or(0);
            if len>16_000_000 { return; }
            if buf.len()>=e+len { break; }
        }
        if buf.len()>16_100_000 { return; }
    }
    let e=end.unwrap(); let head=String::from_utf8_lossy(&buf[..e]);
    let path=head.split_whitespace().nth(1).unwrap_or("/");
    let (route,query)=path.split_once('?').unwrap_or((path,""));
    if let Some(expected)=session {
        let supplied=head.lines().skip(1).filter_map(|l|l.split_once(':'))
            .find(|(name,_)|name.eq_ignore_ascii_case("x-fluxscope-token"))
            .map(|(_,value)|value.trim()).unwrap_or("");
        let valid=supplied.len()==expected.len() && supplied.bytes().zip(expected.bytes())
            .fold(0u8,|diff,(a,b)|diff|(a^b))==0;
        if !valid || !head.starts_with("POST ") || !matches!(route,"/api/board"|"/api/distributed"|"/api/analyze") {
            let _=stream.write_all(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
            return
        }
    }
    let params: std::collections::HashMap<_,_> = query.split('&').filter_map(|x| x.split_once('=')).collect();
    let (status,ct,data)=match route {
        "/" => ("200 OK","text/html; charset=utf-8",include_str!("workstation.html").to_owned()),
        "/demo.kicad_pcb" => ("200 OK","application/octet-stream",include_str!("demo.kicad_pcb").to_owned()),
        "/demo-solid.kicad_pcb" => ("200 OK","application/octet-stream",include_str!("demo-solid.kicad_pcb").to_owned()),
        "/demo-slotted.kicad_pcb" => ("200 OK","application/octet-stream",include_str!("demo-slotted.kicad_pcb").to_owned()),
        "/api/board" | "/api/analyze" | "/api/distributed" | "/api/suggest" => {
            let body=std::str::from_utf8(&buf[e..]).unwrap_or("");
            match geometry::api(route,body,&params) {
                Ok(s)=>("200 OK","application/json",s),
                Err(e)=>("400 Bad Request","application/json",format!("{{\"error\":{}}}",esc(&e)))
            }
        }
        "/api/scan" => {
            let body=std::str::from_utf8(&buf[e..]).unwrap_or("");
            let net=params.get("net").and_then(|x| decode(x)).unwrap_or_default();
            let amps=params.get("amps").and_then(|x| x.parse().ok()).unwrap_or(1.0);
            let height=params.get("height").and_then(|x| x.parse().ok()).unwrap_or(1.0);
            match scan(body,&net,amps,height) {
                Ok(s)=>("200 OK","application/json",s),
                Err(e)=>("400 Bad Request","application/json",format!("{{\"error\":{}}}",esc(&e)))
            }
        }
        _ => ("404 Not Found","text/plain","Not found".into())
    };
    let header=format!("HTTP/1.1 {status}\r\nContent-Type: {ct}\r\nContent-Length: {}\r\nConnection: close\r\nCache-Control: no-store\r\n\r\n",data.len());
    let _=stream.write_all(header.as_bytes()); let _=stream.write_all(data.as_bytes());
}
fn decode(s: &str) -> Option<String> {
    let mut v=Vec::new(); let b=s.as_bytes(); let mut i=0;
    while i<b.len() { if b[i]==b'%' && i+2<b.len() { v.push(u8::from_str_radix(std::str::from_utf8(&b[i+1..i+3]).ok()?,16).ok()?); i+=3; } else { v.push(if b[i]==b'+' {b' '} else {b[i]}); i+=1; } }
    String::from_utf8(v).ok()
}
fn main() -> std::io::Result<()> {
    if std::env::args().any(|a|a=="--plugin-session") {
        let mut token=String::new();
        std::io::stdin().read_line(&mut token)?;
        let token=token.trim().to_owned();
        if token.len()!=64 || !token.bytes().all(|c|c.is_ascii_hexdigit()) {
            return Err(std::io::Error::new(std::io::ErrorKind::InvalidInput,"Invalid session token"))
        }
        let listener=TcpListener::bind(("127.0.0.1",0))?;
        println!("PORT {}",listener.local_addr()?.port());std::io::stdout().flush()?;
        // The parent keeps stdin open for the session. EOF also handles a
        // crashed editor, so the helper does not remain running indefinitely.
        thread::spawn(|| {let mut rest=Vec::new();let _=std::io::stdin().read_to_end(&mut rest);std::process::exit(0);});
        for stream in listener.incoming().flatten() {
            let token=token.clone();thread::spawn(move || serve(stream,Some(&token)));
        }
        return Ok(())
    }
    let port=std::env::var("FLUXSCOPE_PORT").ok().and_then(|v|v.parse::<u16>().ok()).unwrap_or(8787);
    let listener=TcpListener::bind(("127.0.0.1",port))?;
    println!("FluxScope running at http://127.0.0.1:{port}");
    for stream in listener.incoming().flatten() { thread::spawn(move || serve(stream,None)); }
    Ok(())
}


#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finite_wire_matches_analytic_limit() {
        let wire = Segment { a: [-10000.0, 0.0], b: [10000.0, 0.0], net: "1".into() };
        let b = field(&wire, 0.0, 0.0, 1.0, 1.0);
        assert!(b[0].abs() < 1e-9);
        assert!((b[1] + 200.0).abs() < 0.001);
        assert!(b[2].abs() < 1e-9);
        let reverse = Segment { a: wire.b, b: wire.a, net: wire.net.clone() };
        let r = field(&reverse, 0.0, 0.0, 1.0, 1.0);
        assert!((b[1] + r[1]).abs() < 1e-9);
    }

    #[test]
    fn parses_named_and_numeric_nets() {
        let pcb = r#"(kicad_pcb (net 1 "Power rail")
            (segment (start 0 0) (end 2 0) (net 1))
            (segment (start 2 0) (end 2 2) (net "Signal")))"#;
        let tracks = parse(pcb).unwrap();
        assert_eq!(tracks[0].net, "Power rail");
        assert_eq!(tracks[1].net, "Signal");
    }

    #[test]
    fn handles_invalid_input() {
        assert!(parse("not a board").is_err());
        assert!(parse("(kicad_pcb (segment").is_err());
        assert!(parse("(kicad_pcb ())").is_err());
        assert!(scan(include_str!("demo.kicad_pcb"), "", 1.0, 0.0).is_err());
    }

    #[test]
    fn connects_reversed_unordered_segments() {
        let seg = |a,b| Segment { a, b, net: "1".into() };
        let tracks = vec![seg([2.,0.],[1.,0.]), seg([3.,0.],[2.,0.]), seg([0.,0.],[1.,0.])];
        let (ordered, paths) = orient(tracks);
        assert_eq!(paths, 1);
        assert!(ordered.windows(2).all(|w| same(w[0].b,w[1].a)));
    }

    #[test]
    fn demo_is_closed_and_scannable() {
        let tracks = parse(include_str!("demo.kicad_pcb")).unwrap();
        let (ordered, paths) = orient(tracks);
        assert_eq!(paths,1);
        assert!(same(ordered[0].a, ordered.last().unwrap().b));
        let result = scan(include_str!("demo.kicad_pcb"), "DEMO_LOOP", 5.0, 1.0).unwrap();
        assert!(result.contains("\"peak\":"));
    }
}
