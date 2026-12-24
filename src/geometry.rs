use super::{tokens, esc};
use std::collections::{HashMap, BinaryHeap};
use std::cmp::Reverse;
mod distributed;

type P = [f64; 2];
type V = [f64; 3];
#[derive(Debug, Clone)]
struct Node { key: String, args: Vec<String>, children: Vec<Node> }
impl Node {
    fn child(&self, key: &str) -> Option<&Node> { self.children.iter().find(|n| n.key == key) }
    fn value(&self, key: &str) -> Option<&str> { self.child(key)?.args.first().map(String::as_str) }
    fn xy(&self, key: &str) -> Option<P> { xy(&self.child(key)?.args) }
}
fn xy(a: &[String]) -> Option<P> {
    let p = [a.first()?.parse::<f64>().ok()?, a.get(1)?.parse::<f64>().ok()?];
    if p.iter().all(|x| x.is_finite() && x.abs()<1e7) { Some(p) } else { None }
}
fn tree(s: &str) -> Result<Node,String> {
    let t=tokens(s.trim_start_matches('\u{feff}'))?;
    fn read(t: &[String], i: &mut usize, depth: usize) -> Result<Node,String> {
        if depth>100 || t.get(*i).map(String::as_str)!=Some("(") { return Err("Invalid PCB structure".into()); }
        *i+=1;
        let key=t.get(*i).ok_or("Missing list name")?.clone(); *i+=1;
        let mut node=Node {key,args:Vec::new(),children:Vec::new()};
        while *i<t.len() && t[*i]!=")" {
            if t[*i]=="(" { node.children.push(read(t,i,depth+1)?); }
            else { node.args.push(t[*i].clone()); *i+=1; }
        }
        if *i>=t.len() { return Err("Unbalanced PCB parentheses".into()); }
        *i+=1; Ok(node)
    }
    let mut i=0; let n=read(&t,&mut i,0)?;
    if n.key!="kicad_pcb" { return Err("Expected a KiCad PCB".into()); } Ok(n)
}
#[derive(Clone)]
struct Track { a:P,b:P,net:String,layer:String }
#[derive(Clone)]
struct Plane { net:String, layer:String, polygons:Vec<Vec<P>> }
struct Board { tracks:Vec<Track>, planes:Vec<Plane>, edges:Vec<[f64;4]>, pads:Vec<(P,String)>, vias:Vec<P>, layers:Vec<String>, thickness:f64, layer_z:HashMap<String,f64> }
fn net_name(n: &Node, names:&HashMap<String,String>) -> String {
    let v=n.value("net").unwrap_or("");
    names.get(v).filter(|s| !s.is_empty()).map(String::as_str).unwrap_or(v).to_owned()
}
fn board(s:&str) -> Result<Board,String> {
    let root=tree(s)?;
    let mut names=HashMap::new();
    for n in &root.children { if n.key=="net" && n.args.len()>=2 { names.insert(n.args[0].clone(),n.args[1].clone()); } }
    let layers:Vec<String>=root.child("layers").map(|n| n.children.iter().filter_map(|l| l.args.first().filter(|v| v.ends_with(".Cu")).cloned()).collect()).unwrap_or_default();
    let thickness=root.child("general").and_then(|n| n.value("thickness")).and_then(|v| v.parse().ok()).filter(|v:&f64| v.is_finite() && *v>0.0 && *v<100.0).unwrap_or(1.6);
    let mut layer_z=HashMap::new();
    if let Some(stack)=root.child("setup").and_then(|n|n.child("stackup")) {
        let mut depth=0.;let mut first_center=None;
        for l in stack.children.iter().filter(|n|n.key=="layer") {
            let name=l.args.first().map(String::as_str).unwrap_or("");
            if first_center.is_none() && name!="F.Cu" {continue}
            let thick=l.value("thickness").and_then(|v|v.parse::<f64>().ok()).unwrap_or(0.);
            if !thick.is_finite() || thick<0. {continue}
            if name.ends_with(".Cu") {
                let center=depth+thick*0.5;
                let origin=*first_center.get_or_insert(center);
                layer_z.insert(name.to_owned(),origin-center);
            }
            depth+=thick;
        }
    }
    let mut b=Board {tracks:Vec::new(),planes:Vec::new(),edges:Vec::new(),pads:Vec::new(),vias:Vec::new(),layers,thickness,layer_z};
    for n in &root.children {
        match n.key.as_str() {
            "segment" => if let (Some(a),Some(c),Some(l))=(n.xy("start"),n.xy("end"),n.value("layer")) {
                if a!=c { b.tracks.push(Track {a,b:c,net:net_name(n,&names),layer:l.into()}); }
            },
            "via" => if let Some(p)=n.xy("at") { b.vias.push(p); },
            "gr_line" if n.value("layer")==Some("Edge.Cuts") => if let (Some(a),Some(c))=(n.xy("start"),n.xy("end")) { b.edges.push([a[0],a[1],c[0],c[1]]); },
            "gr_rect" if n.value("layer")==Some("Edge.Cuts") => if let (Some(a),Some(c))=(n.xy("start"),n.xy("end")) {
                let p=[a,[c[0],a[1]],c,[a[0],c[1]]];
                for i in 0..4 { let q=p[(i+1)%4]; b.edges.push([p[i][0],p[i][1],q[0],q[1]]); }
            },
            "footprint" => {
                let at=n.child("at").map(|x|x.args.as_slice()).unwrap_or(&[]);
                let origin=xy(at).unwrap_or([0.,0.]);
                let angle=at.get(2).and_then(|v|v.parse::<f64>().ok()).unwrap_or(0.).to_radians();
                for pad in n.children.iter().filter(|x|x.key=="pad") {
                    if let Some(p)=pad.xy("at") {
                        let q=[origin[0]+p[0]*angle.cos()+p[1]*angle.sin(),origin[1]-p[0]*angle.sin()+p[1]*angle.cos()];
                        b.pads.push((q,net_name(pad,&names)));
                    }
                }
            },
            "zone" => {
                let net=net_name(n,&names);
                let mut groups:HashMap<String,Vec<Vec<P>>>=HashMap::new();
                for f in n.children.iter().filter(|x|x.key=="filled_polygon") {
                    let layer=f.value("layer").or_else(||n.value("layer")).unwrap_or("").to_owned();
                    let poly:Vec<P>=f.child("pts").map(|pts|pts.children.iter().filter(|x|x.key=="xy").filter_map(|x|xy(&x.args)).collect()).unwrap_or_default();
                    if poly.len()>=3 && layer.ends_with(".Cu") { groups.entry(layer).or_default().push(poly); }
                }
                for (layer,polygons) in groups { b.planes.push(Plane {net:net.clone(),layer,polygons}); }
            },
            _ => ()
        }
    }
    b.planes.sort_by(|a,c|a.net.cmp(&c.net).then(a.layer.cmp(&c.layer)));
    if b.tracks.is_empty() { return Err("No straight copper tracks found".into()); }
    Ok(b)
}
fn dist(a:P,b:P)->f64 { (a[0]-b[0]).hypot(a[1]-b[1]) }
fn line_dist(p:P,a:P,b:P)->f64 {
    let d=[b[0]-a[0],b[1]-a[1]]; let l=d[0]*d[0]+d[1]*d[1];
    let t=if l>0. { (((p[0]-a[0])*d[0]+(p[1]-a[1])*d[1])/l).clamp(0.,1.) } else { 0. };
    dist(p,[a[0]+t*d[0],a[1]+t*d[1]])
}
fn inside(p:P, poly:&[P])->bool {
    let mut hit=false; let mut j=poly.len()-1;
    for i in 0..poly.len() {
        let a=poly[i]; let b=poly[j];
        if (a[1]>p[1])!=(b[1]>p[1]) && p[0] < (b[0]-a[0])*(p[1]-a[1])/(b[1]-a[1])+a[0] { hit=!hit; }
        j=i;
    } hit
}
fn copper(p:P, plane:&Plane)->bool { plane.polygons.iter().any(|poly|inside(p,poly)) }
fn copper_line(a:P,b:P,plane:&Plane)->bool {
    let d=[b[0]-a[0],b[1]-a[1]];
    let cross2=|u:P,v:P|u[0]*v[1]-u[1]*v[0];
    let mut ts=vec![0.,1.];
    for poly in &plane.polygons {
        for i in 0..poly.len() {
            let c=poly[i];let e=poly[(i+1)%poly.len()];
            if c[0].min(e[0])>a[0].max(b[0]) || c[0].max(e[0])<a[0].min(b[0]) ||
               c[1].min(e[1])>a[1].max(b[1]) || c[1].max(e[1])<a[1].min(b[1]) {continue}
            let v=[e[0]-c[0],e[1]-c[1]];let den=cross2(d,v);
            if den.abs()<1e-12 {continue}
            let q=[c[0]-a[0],c[1]-a[1]];let t=cross2(q,v)/den;let u=cross2(q,d)/den;
            if t>0. && t<1. && u>=0. && u<=1. {ts.push(t);}
        }
    }
    ts.sort_by(f64::total_cmp);
    ts.windows(2).all(|w| {
        if w[1]-w[0]<1e-10 {return true}
        let t=(w[0]+w[1])*0.5;
        copper([a[0]+d[0]*t,a[1]+d[1]*t],plane)
    })
}
fn key(p:P)->(i64,i64) { ((p[0]*1e6).round() as i64,(p[1]*1e6).round() as i64) }
#[derive(Clone)]
struct Path { net:String,layer:String, points:Vec<P> }
fn paths(b:&Board)->Vec<Path> {
    let mut groups:HashMap<(String,String),Vec<&Track>>=HashMap::new();
    for t in &b.tracks { groups.entry((t.net.clone(),t.layer.clone())).or_default().push(t); }
    let mut groups:Vec<_>=groups.into_iter().collect(); groups.sort_by(|a,c|a.0.cmp(&c.0));
    let mut out=Vec::new();
    for ((net,layer),mut ts) in groups {
        ts.sort_by_key(|t| { let a=key(t.a);let c=key(t.b); if a<c {(a,c)} else {(c,a)} });
        let mut adj:HashMap<(i64,i64),Vec<usize>>=HashMap::new();
        for (i,t) in ts.iter().enumerate() { adj.entry(key(t.a)).or_default().push(i); adj.entry(key(t.b)).or_default().push(i); }
        let mut used=vec![false;ts.len()];
        for pass in 0..2 {
            for i in 0..ts.len() {
                if used[i] { continue; }
                let t=ts[i]; let ka=key(t.a);let kb=key(t.b);
                let da=adj[&ka].len();let db=adj[&kb].len();
                let start=if pass==0 { if da!=2 {Some(t.a)} else if db!=2 {Some(t.b)} else {None} } else { Some(if ka<kb {t.a} else {t.b}) };
                let Some(mut p)=start else {continue};
                let mut pts=vec![p]; let mut idx=i;
                loop {
                    used[idx]=true; let t=ts[idx]; p=if key(p)==key(t.a) {t.b} else {t.a}; pts.push(p);
                    let next=&adj[&key(p)]; if next.len()!=2 {break;}
                    if let Some(n)=next.iter().find(|&&n|!used[n]) {idx=*n;} else {break;}
                }
                out.push(Path {net:net.clone(),layer:layer.clone(),points:pts});
            }
        }
    } out
}
// Rasterize each polygon by scanline. Boundary buckets keep edge tests local
// to the rows traversed by a candidate grid move.
struct GridCopper {
    valid:Vec<bool>, edges:Vec<(P,P)>, rows:Vec<Vec<usize>>, y0:f64, step:f64
}
impl GridCopper {
    fn new(plane:&Plane,lo:P,step:f64,w:usize,h:usize)->Self {
        let mut valid=vec![false;w*h];let mut edges=Vec::new();let mut rows=vec![Vec::new();h];
        for poly in &plane.polygons {
            let mut crossings=vec![Vec::<f64>::new();h];
            let mut multiplicity:HashMap<((i64,i64),(i64,i64)),usize>=HashMap::new();
            for k in 0..poly.len() {
                let a=key(poly[k]);let b=key(poly[(k+1)%poly.len()]);
                *multiplicity.entry(if a<b {(a,b)} else {(b,a)}).or_default()+=1;
            }
            for k in 0..poly.len() {
                let a=poly[k];let b=poly[(k+1)%poly.len()];
                if a[1].max(b[1])<lo[1] || a[1].min(b[1])>lo[1]+(h-1) as f64*step {continue}
                let low=(((a[1].min(b[1])-lo[1])/step).floor() as isize).clamp(0,h as isize-1) as usize;
                let high=(((a[1].max(b[1])-lo[1])/step).ceil() as isize).clamp(0,h as isize-1) as usize;
                let ka=key(a);let kb=key(b);
                let boundary=multiplicity[&if ka<kb {(ka,kb)} else {(kb,ka)}]%2==1;
                let id=edges.len();edges.push((a,b));
                for y in low..=high {
                    // KiCad joins holes using coincident, reversed zero-width seams.
                    if boundary {rows[y].push(id);}
                    let yy=lo[1]+y as f64*step;
                    if (a[1]>yy)!=(b[1]>yy) {
                        crossings[y].push(a[0]+(b[0]-a[0])*(yy-a[1])/(b[1]-a[1]));
                    }
                }
            }
            for (y,xs) in crossings.iter_mut().enumerate() {
                xs.sort_by(f64::total_cmp);
                for pair in xs.chunks_exact(2) {
                    let l=(((pair[0]-lo[0])/step).ceil() as isize).max(0) as usize;
                    let r=(((pair[1]-lo[0])/step).floor() as isize).min(w as isize-1);
                    if r>=l as isize {for x in l..=r as usize {valid[y*w+x]=true;}}
                }
            }
        }
        Self {valid,edges,rows,y0:lo[1],step}
    }
    fn clear_move(&self,a:P,b:P)->bool {
        let h=self.rows.len();
        let row=|y:f64| (((y-self.y0)/self.step).floor() as isize).clamp(0,h as isize-1) as usize;
        let d=[b[0]-a[0],b[1]-a[1]];
        let cross=|u:P,v:P|u[0]*v[1]-u[1]*v[0];
        for ids in &self.rows[row(a[1].min(b[1]))..=row(a[1].max(b[1]))] {
            for &id in ids {
                let (c,e)=self.edges[id];
                if c[0].min(e[0])>a[0].max(b[0]) || c[0].max(e[0])<a[0].min(b[0]) {continue}
                let v=[e[0]-c[0],e[1]-c[1]];let den=cross(d,v);
                if den.abs()<1e-12 {continue}
                let q=[c[0]-a[0],c[1]-a[1]];let t=cross(q,v)/den;let u=cross(q,d)/den;
                if t>1e-9 && t<1.-1e-9 && u>=0. && u<=1. {return false}
            }
        }
        true
    }
}
fn route(start:P,end:P,plane:&Plane,forward:&[P])->Option<Vec<P>> {
    if forward.windows(2).all(|w| copper_line(w[0],w[1],plane)) &&
       copper(start,plane) && copper(end,plane) { return Some(forward.to_vec()); }
    let mut lo=[f64::INFINITY;2];let mut hi=[f64::NEG_INFINITY;2];
    for poly in &plane.polygons {for p in poly {for k in 0..2 {lo[k]=lo[k].min(p[k]);hi[k]=hi[k].max(p[k]);}}}
    if !lo[0].is_finite() {return None}
    let step=((hi[0]-lo[0]).max(hi[1]-lo[1])/150.).max(0.25);
    let w=((hi[0]-lo[0])/step).ceil() as usize+1; let h=((hi[1]-lo[1])/step).ceil() as usize+1;
    if w*h>25000 {return None}
    let pos=|i:usize|[lo[0]+(i%w) as f64*step,lo[1]+(i/w) as f64*step];
    let grid=GridCopper::new(plane,lo,step,w,h);
    let valid=&grid.valid;
    let snap=|p:P| -> Option<usize> {
        let on_copper=copper(p,plane);
        (0..w*h).filter(|&i|valid[i] && if on_copper {dist(p,pos(i))<=step*2. && copper_line(p,pos(i),plane)} else {dist(p,pos(i))<=2.0})
            .min_by(|&a,&b|dist(p,pos(a)).total_cmp(&dist(p,pos(b))))
    };
    let src=snap(start)?;let dst=snap(end)?;
    let mut costs=vec![u64::MAX;w*h];let mut prev=vec![usize::MAX;w*h];let mut heap=BinaryHeap::new();
    costs[src]=0;heap.push(Reverse((0u64,src)));
    while let Some(Reverse((cost,i)))=heap.pop() {
        if cost!=costs[i] {continue} if i==dst {break}
        let x=(i%w) as isize;let y=(i/w) as isize;
        for dy in -1..=1 {for dx in -1..=1 {
            if dx==0 && dy==0 {continue}
            let nx=x+dx;let ny=y+dy;
            if nx<0 || ny<0 || nx>=w as isize || ny>=h as isize {continue}
            let j=ny as usize*w+nx as usize;
            if !valid[j] || !grid.clear_move(pos(i),pos(j)) {continue}
            if dx!=0 && dy!=0 && (!valid[y as usize*w+nx as usize] || !valid[ny as usize*w+x as usize]) {continue}
            let p=pos(j);
            let d=forward.windows(2).map(|s|line_dist(p,s[0],s[1])).fold(f64::INFINITY,f64::min);
            let extra=(dist(pos(i),p)*(1.+d/3.)*1000.).round().max(1.) as u64;
            let nc=cost.saturating_add(extra);
            if nc<costs[j] {costs[j]=nc;prev[j]=i;heap.push(Reverse((nc,j)));}
        }}
    }
    if costs[dst]==u64::MAX {return None}
    let mut p=vec![end];let mut i=dst;p.push(pos(i));
    while i!=src {i=prev[i];p.push(pos(i));}
    p.push(start);p.reverse();
    p.dedup_by(|a,b|dist(*a,*b)<1e-8);
    let mut simple:Vec<P>=Vec::new();
    for q in p {
        while simple.len()>=2 && line_dist(simple[simple.len()-1],simple[simple.len()-2],q)<1e-7 && copper_line(simple[simple.len()-2],q,plane) {simple.pop();}
        simple.push(q);
    }
    Some(simple)
}

fn jpoint(p:P)->String {format!("[{},{}]",p[0],p[1])}
fn jpoints(p:&[P])->String {format!("[{}]",p.iter().map(|&q|jpoint(q)).collect::<Vec<_>>().join(","))}
fn jstrs(p:&[String])->String {format!("[{}]",p.iter().map(|s|esc(s)).collect::<Vec<_>>().join(","))}
fn metadata(b:&Board, ps:&[Path])->String {
    let tracks=b.tracks.iter().map(|t|format!("{{\"a\":{},\"b\":{},\"net\":{},\"layer\":{}}}",jpoint(t.a),jpoint(t.b),esc(&t.net),esc(&t.layer))).collect::<Vec<_>>().join(",");
    let planes=b.planes.iter().map(|p|format!("{{\"net\":{},\"layer\":{},\"polygons\":[{}]}}",esc(&p.net),esc(&p.layer),p.polygons.iter().map(|v|jpoints(v)).collect::<Vec<_>>().join(","))).collect::<Vec<_>>().join(",");
    let paths=ps.iter().map(|p|format!("{{\"net\":{},\"layer\":{},\"points\":{}}}",esc(&p.net),esc(&p.layer),jpoints(&p.points))).collect::<Vec<_>>().join(",");
    let edges=b.edges.iter().map(|e|format!("[{},{},{},{}]",e[0],e[1],e[2],e[3])).collect::<Vec<_>>().join(",");
    let pads=b.pads.iter().map(|(p,n)|format!("{{\"at\":{},\"net\":{}}}",jpoint(*p),esc(n))).collect::<Vec<_>>().join(",");
    let zs=b.layers.iter().map(|l|format!("{}:{}",esc(l),z_for(b,l))).collect::<Vec<_>>().join(",");
    format!("{{\"tracks\":[{tracks}],\"planes\":[{planes}],\"paths\":[{paths}],\"edges\":[{edges}],\"pads\":[{pads}],\"vias\":{},\"layers\":{},\"layerZ\":{{{zs}}},\"thickness\":{}}}",jpoints(&b.vias),jstrs(&b.layers),b.thickness)
}
fn sub(a:V,b:V)->V {[a[0]-b[0],a[1]-b[1],a[2]-b[2]]}
fn dot(a:V,b:V)->f64 {a[0]*b[0]+a[1]*b[1]+a[2]*b[2]}
fn cross(a:V,b:V)->V {[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]]}
fn wire(a:V,b:V,p:V,amps:f64)->V {
    let d=sub(b,a); let len=dot(d,d).sqrt(); if len<1e-10 {return [0.;3]}
    let u=[d[0]/len,d[1]/len,d[2]/len]; let r=sub(p,a); let t=dot(r,u);
    let q=[r[0]-u[0]*t,r[1]-u[1]*t,r[2]-u[2]*t]; let rho=dot(q,q).max(1e-12);
    let f=100.*amps/rho*(t/(rho+t*t).sqrt()-(t-len)/(rho+(t-len)*(t-len)).sqrt());
    let c=cross(u,q); [c[0]*f,c[1]*f,c[2]*f]
}
fn at(p:P,z:f64)->V {[p[0],p[1],z]}
fn add(a:&mut V,b:V) {for k in 0..3 {a[k]+=b[k];}}
fn z_for(b:&Board,layer:&str)->f64 {
    if let Some(z)=b.layer_z.get(layer) {return *z}
    let i=b.layers.iter().position(|l|l==layer).unwrap_or(0);
    -b.thickness*(i as f64)/(b.layers.len().saturating_sub(1).max(1) as f64)
}
fn analyze(b:&Board,ps:&[Path],path_idx:usize,plane_idx:usize,amps:f64,height:f64,separation:f64)->Result<String,String> {
    if !amps.is_finite() || amps.abs()>1000. || !height.is_finite() || !(0.05..=100.).contains(&height) || !separation.is_finite() || !(0.01..=100.).contains(&separation) {return Err("Invalid current, height or plane separation".into())}
    let path=ps.get(path_idx).ok_or("Select a track path")?;
    if path.points.len()>1000 {return Err("Path exceeds 999 segments".into())}
    let plane=b.planes.get(plane_idx);
    let start=path.points[0];let end=*path.points.last().unwrap();
    let closed=key(start)==key(end);
    let ret=if closed {None} else {plane.and_then(|p|route(start,end,p,&path.points))};
    let links=if let (Some(r),Some(pl))=(&ret,plane) {
        if r.len()>=2 {
            [if copper(start,pl) {0.} else {dist(r[0],r[1])},
             if copper(end,pl) {0.} else {dist(r[r.len()-1],r[r.len()-2])}]
        } else {[0.,0.]}
    } else {[0.,0.]};
    let mut unsupported=Vec::new();
    if let Some(pl)=plane {
        for w in path.points.windows(2) {
            let n=(dist(w[0],w[1])/0.5).ceil().clamp(1.,2000.) as usize;
            let mut run:Option<P>=None;
            for i in 0..=n {
                let t=i as f64/n as f64;let p=[w[0][0]+(w[1][0]-w[0][0])*t,w[0][1]+(w[1][1]-w[0][1])*t];
                if !copper(p,pl) {if run.is_none() {run=Some(p);}}
                else if let Some(a)=run.take() {unsupported.push([a,p]);}
                if i==n {if let Some(a)=run.take() {unsupported.push([a,p]);}}
            }
        }
    }
    let z=z_for(b,&path.layer);
    let pz=plane.map(|p|if z_for(b,&p.layer)>z {z+separation} else {z-separation}).unwrap_or(z-separation);
    let length=|v:&[P]|v.windows(2).map(|w|dist(w[0],w[1])).sum::<f64>();
    let fl=length(&path.points);let rl=ret.as_ref().map(|v|length(v)).unwrap_or(0.);
    let area=ret.as_ref().map(|r|{
        let mut looppts=path.points.clone();looppts.extend(r.iter().rev().copied());
        (0..looppts.len()).map(|i|{let a=looppts[i];let c=looppts[(i+1)%looppts.len()];a[0]*c[1]-c[0]*a[1]}).sum::<f64>().abs()/2.
    }).unwrap_or_else(|| if closed {
        path.points.windows(2).map(|w|w[0][0]*w[1][1]-w[1][0]*w[0][1]).sum::<f64>().abs()/2.
    } else {0.});
    let mut lo=[f64::INFINITY;2];let mut hi=[f64::NEG_INFINITY;2];
    for &p in path.points.iter().chain(ret.iter().flatten()) {for k in 0..2 {lo[k]=lo[k].min(p[k]);hi[k]=hi[k].max(p[k]);}}
    let pad=((hi[0]-lo[0]).max(hi[1]-lo[1])*0.12).max(height*2.).max(1.);
    for k in 0..2 {lo[k]-=pad;hi[k]+=pad;}
    let (w,h)=(120usize,80usize);let mut fvals=Vec::new();let mut cvals=Vec::new();let mut diff=Vec::new();let mut fp=0f64;let mut cp=0f64;
    for j in 0..h {for i in 0..w {
        let p=[lo[0]+(hi[0]-lo[0])*i as f64/(w-1) as f64,lo[1]+(hi[1]-lo[1])*j as f64/(h-1) as f64,height];
        let mut f=[0.;3];
        for q in path.points.windows(2) {add(&mut f,wire(at(q[0],z),at(q[1],z),p,amps));}
        let fm=dot(f,f).sqrt();fp=fp.max(fm);fvals.push(fm);
        if let Some(r)=&ret {
            let mut c=f;
            for q in r.windows(2) {add(&mut c,wire(at(q[1],pz),at(q[0],pz),p,amps));}
            add(&mut c,wire(at(start,pz),at(start,z),p,amps));
            add(&mut c,wire(at(end,z),at(end,pz),p,amps));
            let cm=dot(c,c).sqrt();cp=cp.max(cm);cvals.push(cm);diff.push(cm-fm);
        }
    }}
    let nums=|v:&Vec<f64>|v.iter().map(|n|format!("{n:.4}")).collect::<Vec<_>>().join(",");
    let status=if closed {"closed-forward"} else if plane.is_none() {"no-plane"} else if ret.is_none() {"unroutable"} else {"estimated"};
    let us=unsupported.iter().map(|q|format!("[{},{}]",jpoint(q[0]),jpoint(q[1]))).collect::<Vec<_>>().join(",");
    Ok(format!("{{\"status\":{},\"return\":{},\"links\":[{},{}],\"traceZ\":{z},\"planeZ\":{pz},\"length\":{fl},\"returnLength\":{rl},\"area\":{area},\"unsupported\":[{us}],\"bounds\":[{},{},{},{}],\"width\":{w},\"height\":{h},\"forwardPeak\":{fp},\"combinedPeak\":{},\"forward\":[{}],\"combined\":[{}],\"difference\":[{}]}}",
        esc(status),ret.as_ref().map(|r|jpoints(r)).unwrap_or("null".into()),links[0],links[1],lo[0],lo[1],hi[0],hi[1],if ret.is_some(){cp.to_string()}else{"null".into()},nums(&fvals),nums(&cvals),nums(&diff)))
}

pub fn api(route:&str,body:&str,params:&HashMap<&str,&str>)->Result<String,String> {
    let b=board(body)?;let ps=paths(&b);
    if route=="/api/board" {return Ok(metadata(&b,&ps))}
    let idx=|k:&str|params.get(k).and_then(|s|s.parse::<usize>().ok()).unwrap_or(0);
    let num=|k:&str,d:f64|params.get(k).and_then(|s|s.parse::<f64>().ok()).unwrap_or(d);
    if route=="/api/suggest" {
        let suggested=distributed::suggest(&b,&ps,idx("plane"),num("window",12.));
        return Ok(format!("{{\"path\":{}}}",suggested.map(|i|i.to_string()).unwrap_or("null".into())));
    }
    if route=="/api/distributed" {
        return distributed::analyze(&b,&ps,idx("path"),idx("plane"),num("amps",1.),
            num("height",1.),num("separation",b.thickness),num("frequency",100000.),num("copper",35.),
            num("window",12.),num("lateral",0.5),num("contact",2.));
    }
    analyze(&b,&ps,idx("path"),idx("plane"),num("amps",1.),num("height",1.),num("separation",b.thickness))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stackup_uses_copper_centers() {
        let pcb=r#"(kicad_pcb
          (general (thickness 1.6))
          (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
          (setup (stackup
            (layer "F.Cu" (type "copper") (thickness 0.035))
            (layer "dielectric 1" (type "core") (thickness 1.51))
            (layer "B.Cu" (type "copper") (thickness 0.035))))
          (segment (start 0 0) (end 1 0) (layer "F.Cu") (net "S")))"#;
        let b=board(pcb).unwrap();
        assert!((z_for(&b,"B.Cu")+1.545).abs()<1e-9);
    }
    fn rect(x0:f64,y0:f64,x1:f64,y1:f64)->Vec<P> {
        vec![[x0,y0],[x1,y0],[x1,y1],[x0,y1]]
    }
    fn plane(polygons:Vec<Vec<P>>)->Plane {
        Plane {net:"GND".into(),layer:"B.Cu".into(),polygons}
    }
    #[test]
    fn narrow_gap_never_bridges_islands() {
        let p=plane(vec![rect(0.,0.,4.99,10.),rect(5.01,0.,10.,10.)]);
        assert!(!copper_line([1.,5.],[9.,5.],&p));
        assert!(route([1.,5.],[9.,5.],&p,&[[1.,5.],[9.,5.]]).is_none());
    }
    #[test]
    fn slotted_plane_requires_detour() {
        let solid=board(include_str!("demo-solid.kicad_pcb")).unwrap();
        let slotted=board(include_str!("demo-slotted.kicad_pcb")).unwrap();
        let path=paths(&solid)[0].clone();
        let a=route(path.points[0],*path.points.last().unwrap(),&solid.planes[0],&path.points).unwrap();
        let b=route(path.points[0],*path.points.last().unwrap(),&slotted.planes[0],&path.points).unwrap();
        let len=|p:&[P]|p.windows(2).map(|w|dist(w[0],w[1])).sum::<f64>();
        assert!((len(&a)-path.points.windows(2).map(|w|dist(w[0],w[1])).sum::<f64>()).abs()<1e-6);
        assert!(len(&b)>len(&a)+5.);
        assert!(b.windows(2).all(|w|copper_line(w[0],w[1],&slotted.planes[0])));
    }
    #[test]
    fn opposite_currents_cancel_at_distance() {
        let p=[0.,10.,1.];
        let a=wire([-100.,0.,0.],[100.,0.,0.],p,1.);
        let b=wire([100.,0.,-0.1],[-100.,0.,-0.1],p,1.);
        let mut c=a;add(&mut c,b);
        assert!(dot(c,c).sqrt()<dot(a,a).sqrt()*0.02);
    }
    #[test]
    fn endpoint_links_are_bounded() {
        let p=plane(vec![rect(0.,0.,10.,10.)]);
        assert!(route([-0.5,5.],[9.,5.],&p,&[[-0.5,5.],[9.,5.]]).is_some());
        assert!(route([-3.,5.],[9.,5.],&p,&[[-3.,5.],[9.,5.]]).is_none());
    }
}
