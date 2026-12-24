use super::*;
use std::ops::{Add, Sub, Mul, Div, AddAssign};

#[derive(Clone, Copy, Default, Debug)]
struct C { re:f64, im:f64 }
impl C {
    fn new(re:f64,im:f64)->Self {Self {re,im}}
    fn conj(self)->Self {Self::new(self.re,-self.im)}
    fn norm2(self)->f64 {self.re*self.re+self.im*self.im}
    fn scale(self,s:f64)->Self {Self::new(self.re*s,self.im*s)}
}
impl Add for C {type Output=Self;fn add(self,b:Self)->Self {Self::new(self.re+b.re,self.im+b.im)}}
impl Sub for C {type Output=Self;fn sub(self,b:Self)->Self {Self::new(self.re-b.re,self.im-b.im)}}
impl Mul for C {type Output=Self;fn mul(self,b:Self)->Self {Self::new(self.re*b.re-self.im*b.im,self.re*b.im+self.im*b.re)}}
impl Div for C {type Output=Self;fn div(self,b:Self)->Self {(self*b.conj()).scale(1./b.norm2())}}
impl AddAssign for C {fn add_assign(&mut self,b:Self){*self=*self+b;}}
const ONE:C=C{re:1.,im:0.};
fn inner(a:&[C],b:&[C])->C {a.iter().zip(b).fold(C::default(),|s,(&x,&y)|s+x.conj()*y)}
fn norm(a:&[C])->f64 {inner(a,a).re.max(0.).sqrt()}

#[derive(Clone,Copy)]
struct Edge {a:usize,b:usize,y:C}
struct Mesh {
    points:Vec<P>, edges:Vec<Edge>, active:Vec<bool>, source:usize, sink:usize,
    pitch:f64, w:usize, h:usize, origin:P, links:[f64;2],
}
// A contact may begin outside copper (an assumed via/contact link). Only the
// initial non-copper interval may be bridged, within the assumed radius.
fn contact_gap(a:P,b:P,plane:&Plane,max_gap:f64)->Option<f64> {
    let d=[b[0]-a[0],b[1]-a[1]];
    let cross=|u:P,v:P|u[0]*v[1]-u[1]*v[0];
    let mut ts=vec![0.,1.];
    for poly in &plane.polygons {for j in 0..poly.len() {
        let c=poly[j];let e=poly[(j+1)%poly.len()];
        if c[0].min(e[0])>a[0].max(b[0]) || c[0].max(e[0])<a[0].min(b[0]) ||
           c[1].min(e[1])>a[1].max(b[1]) || c[1].max(e[1])<a[1].min(b[1]) {continue}
        let v=[e[0]-c[0],e[1]-c[1]];let den=cross(d,v);
        if den.abs()<1e-12 {continue}
        let q=[c[0]-a[0],c[1]-a[1]];let t=cross(q,v)/den;let u=cross(q,d)/den;
        if t>0. && t<1. && u>=0. && u<=1. {ts.push(t);}
    }}
    ts.sort_by(f64::total_cmp);
    let mut gap=0.;let mut entered=false;
    for t in ts.windows(2) {
        if t[1]-t[0]<1e-10 {continue}
        let mid=(t[0]+t[1])*0.5;let p=[a[0]+mid*d[0],a[1]+mid*d[1]];
        if copper(p,plane) {entered=true;}
        else if entered {return None}
        else {gap+=dist(a,b)*(t[1]-t[0]);}
    }
    if entered && gap<=max_gap+1e-8 {Some(gap)} else {None}
}
fn mesh(plane:&Plane,path:&[P],frequency:f64,copper_um:f64,separation:f64,margin:f64,contact_radius:f64)->Result<Mesh,String> {
    let mut lo=[f64::INFINITY;2];let mut hi=[f64::NEG_INFINITY;2];
    for poly in &plane.polygons {for p in poly {for k in 0..2 {lo[k]=lo[k].min(p[k]);hi[k]=hi[k].max(p[k]);}}}
    if !lo[0].is_finite() {return Err("Selected plane has no filled copper".into())}
    // A local, insulated sheet window resolves contact clearances and narrow
    // slots. The user can enlarge it to test sensitivity to the boundary.
    for k in 0..2 {
        let pmin=path.iter().map(|p|p[k]).fold(f64::INFINITY,f64::min);
        let pmax=path.iter().map(|p|p[k]).fold(f64::NEG_INFINITY,f64::max);
        lo[k]=lo[k].max(pmin-margin);hi[k]=hi[k].min(pmax+margin);
    }
    if hi[0]<=lo[0] || hi[1]<=lo[1] {return Err("Forward path is outside the selected copper window".into())}
    let pitch=((hi[0]-lo[0]).max(hi[1]-lo[1])/120.).max(0.15);
    let w=((hi[0]-lo[0])/pitch).ceil() as usize+1;
    let h=((hi[1]-lo[1])/pitch).ceil() as usize+1;
    if w*h>16000 {return Err("Copper mesh exceeds the bounded grid".into())}
    let grid=GridCopper::new(plane,lo,pitch,w,h);
    let points:Vec<P>=(0..w*h).map(|i|[lo[0]+(i%w) as f64*pitch,lo[1]+(i/w) as f64*pitch]).collect();
    let start=path[0];let end=*path.last().unwrap();
    let resistance=1.72e-8/(copper_um*1e-6);
    let mut edges=Vec::new();let mut adjacent=vec![Vec::new();w*h];
    for i in 0..points.len() {
        if !grid.valid[i] {continue}
        for j in [if i%w+1<w {Some(i+1)} else {None},if i/w+1<h {Some(i+w)} else {None}].into_iter().flatten() {
            if !grid.valid[j] || !grid.clear_move(points[i],points[j]) {continue}
            let mid=[(points[i][0]+points[j][0])*0.5,(points[i][1]+points[j][1])*0.5];
            let d=path.windows(2).map(|s|line_dist(mid,s[0],s[1])).fold(f64::INFINITY,f64::min);
            // Local heuristic inductance per square. No mutual inductance matrix.
            let hm=separation*1e-3;
            let inductance=4.*std::f64::consts::PI*1e-7*hm*(1.+(d/separation).powi(2));
            let reactance=2.*std::f64::consts::PI*frequency*inductance/resistance;
            let y=ONE/C::new(1.,reactance);
            let id=edges.len();edges.push(Edge {a:i,b:j,y});
            adjacent[i].push((j,id));adjacent[j].push((i,id));
        }
    }
    // Label all components before choosing contacts. The closest independent
    // snaps may lie on different islands even when a nearby connected pair exists.
    let mut component=vec![usize::MAX;points.len()];let mut label=0;
    for i in 0..points.len() {
        if !grid.valid[i] || component[i]!=usize::MAX {continue}
        let mut stack=vec![i];component[i]=label;
        while let Some(j)=stack.pop() {
            for &(k,_) in &adjacent[j] {if component[k]==usize::MAX {component[k]=label;stack.push(k);}}
        }
        label+=1;
    }
    let candidates=|p:P| {
        let on=copper(p,plane);
        let mut near:Vec<_>=(0..points.len()).filter(|&i|grid.valid[i] &&
            dist(p,points[i])<=contact_radius+1.5*pitch).collect();
        near.sort_by(|&a,&b|dist(p,points[a]).total_cmp(&dist(p,points[b])));
        // Both ends of a short trace may snap to the same node. Keep the
        // second closest valid alternative on each island for that case.
        let mut counts=vec![0u8;label];
        let mut found=Vec::new();
        for i in near {
            if counts[component[i]]==2 {continue}
            let gap=if on {if grid.clear_move(p,points[i]) {Some(0.)} else {None}}
                else {contact_gap(p,points[i],plane,contact_radius)};
            if let Some(g)=gap {found.push((i,g));counts[component[i]]+=1;}
        }
        found
    };
    let sources=candidates(end);let sinks=candidates(start);
    let mut pair=None;let mut best=f64::INFINITY;
    for &(a,ga) in &sources {for &(c,gc) in &sinks {
        if a==c || component[a]!=component[c] {continue}
        let d=dist(end,points[a])+dist(start,points[c]);
        if d<best {best=d;pair=Some((a,c,ga,gc));}
    }}
    let (source,sink,source_gap,sink_gap)=pair.ok_or_else(||{
        let nearest=|p:P| plane.polygons.iter().flat_map(|poly| (0..poly.len()).map(move |i|
            line_dist(p,poly[i],poly[(i+1)%poly.len()]))).fold(f64::INFINITY,f64::min);
        format!("No connected copper contacts within {contact_radius:.1} mm of both endpoints (nearest boundaries {:.2}/{:.2} mm). Increase the assumed contact radius only for a hypothetical connection.",
            nearest(end),nearest(start))
    })?;
    let mut active=vec![false;points.len()];let mut stack=vec![source];active[source]=true;
    while let Some(i)=stack.pop() {for &(j,_) in &adjacent[i] {if !active[j] {active[j]=true;stack.push(j);}}}
    if !active[sink] {return Err("Contacts are on disconnected copper islands at this mesh pitch".into())}
    edges.retain(|e|active[e.a] && active[e.b]);
    Ok(Mesh {points,edges,active,source,sink,pitch,w,h,origin:lo,
        links:[source_gap,sink_gap]})
}
fn apply(m:&Mesh,x:&[C],out:&mut [C]) {
    out.fill(C::default());
    for e in &m.edges {
        let i=(x[e.a]-x[e.b])*e.y;
        out[e.a]+=i;out[e.b]=out[e.b]-i;
    }
    for i in 0..out.len() {if !m.active[i] || i==m.sink {out[i]=x[i];}}
}
fn solve(m:&Mesh)->Result<(Vec<C>,usize,f64),String> {
    let n=m.points.len();let zero=C::default();
    let mut diag=vec![zero;n];
    for e in &m.edges {diag[e.a]+=e.y;diag[e.b]+=e.y;}
    for i in 0..n {if !m.active[i] || i==m.sink {diag[i]=ONE;}}
    // Preconditioned conjugate orthogonal conjugate gradient for the complex
    // symmetric grounded Laplacian. Its bilinear product has no conjugation.
    let bilinear=|a:&[C],b:&[C]|a.iter().zip(b).fold(zero,|s,(&x,&y)|s+x*y);
    let mut x=vec![zero;n];let mut r=vec![zero;n];r[m.source]=ONE;
    let mut p:Vec<C>=(0..n).map(|i|r[i]/diag[i]).collect();
    let mut ap=vec![zero;n];let mut z=vec![zero;n];
    let mut rho=bilinear(&r,&p);
    for it in 0..6000 {
        apply(m,&p,&mut ap);
        let den=bilinear(&p,&ap);if den.norm2()<1e-45 || rho.norm2()<1e-45 {break}
        let alpha=rho/den;
        for i in 0..n {x[i]+=alpha*p[i];r[i]=r[i]-alpha*ap[i];}
        if norm(&r)<1e-7 {
            let mut check=vec![zero;n];
            for e in &m.edges {
                let current=(x[e.a]-x[e.b])*e.y;
                check[e.a]+=current;check[e.b]=check[e.b]-current;
            }
            check[m.source]=check[m.source]-ONE;check[m.sink]+=ONE;
            let residual=norm(&check);
            if residual<1e-5 {return Ok((x,it+1,residual))}
            return Err(format!("Current conservation residual {residual:.2e} exceeds tolerance"));
        }
        for i in 0..n {z[i]=r[i]/diag[i];}
        let next=bilinear(&r,&z);let beta=next/rho;
        for i in 0..n {p[i]=z[i]+beta*p[i];}
        rho=next;
    }
    Err("AC sheet solver failed to converge within its iteration limit".into())
}

pub(super) fn suggest(b:&Board,ps:&[Path],plane_idx:usize,margin:f64)->Option<usize> {
    let plane=b.planes.get(plane_idx)?;
    if !margin.is_finite() || !(2. ..=100.).contains(&margin) {return None}
    let length=|p:&Path|p.points.windows(2).map(|q|dist(q[0],q[1])).sum::<f64>();
    let near=|p:P|copper(p,plane) || plane.polygons.iter().any(|poly|
        (0..poly.len()).any(|i|line_dist(p,poly[i],poly[(i+1)%poly.len()])<=2.));
    let mut candidates:Vec<_>=ps.iter().enumerate().filter(|(_,p)|p.layer!=plane.layer &&
        p.net!=plane.net && p.points.len()>=2 && p.points.len()<=100 &&
        key(p.points[0])!=key(*p.points.last().unwrap()) && length(p)>=2.)
        .collect();
    candidates.sort_by(|a,c|length(c.1).total_cmp(&length(a.1)).then(a.0.cmp(&c.0)));
    let mut tries=0;
    for (i,p) in candidates {
        if !near(p.points[0]) || !near(*p.points.last().unwrap()) {continue}
        tries+=1;
        if mesh(plane,&p.points,0.,35.,b.thickness.max(0.01),margin,2.).is_ok() {return Some(i)}
        if tries>=12 {break}
    }
    None
}

pub(super) fn analyze(b:&Board,ps:&[Path],path_idx:usize,plane_idx:usize,amps:f64,
    height:f64,separation:f64,frequency:f64,copper_um:f64,margin:f64,lateral:f64,contact_radius:f64)->Result<String,String> {
    if !amps.is_finite() || amps.abs()>1000. || !height.is_finite() || !(0.05..=100.).contains(&height) ||
       !separation.is_finite() || !(0. ..=100.).contains(&separation) ||
       !frequency.is_finite() || !(0. ..=1e8).contains(&frequency) ||
       !copper_um.is_finite() || !(1. ..=500.).contains(&copper_um) ||
       !margin.is_finite() || !(2. ..=100.).contains(&margin) ||
       !lateral.is_finite() || !(0.01..=100.).contains(&lateral) ||
       !contact_radius.is_finite() || !(0.05..=10.).contains(&contact_radius) {
        return Err("Invalid current, frequency, copper thickness or geometry".into())
    }
    let path=ps.get(path_idx).ok_or("Select a forward track path")?;
    if path.points.len()>1000 {return Err("Forward path exceeds 999 segments".into())}
    let plane=b.planes.get(plane_idx).ok_or("Select a filled return zone")?;
    let coplanar=path.layer==plane.layer;
    if coplanar && path.net==plane.net {return Err("The selected track and reference zone share the same net. Select a different return net.".into())}
    if !coplanar && separation<0.01 {return Err("Interlayer separation must be positive".into())}
    if key(path.points[0])==key(*path.points.last().unwrap()) {
        return Err("Select an open forward path for the distributed return model".into())
    }
    let z=z_for(b,&path.layer);
    let pz=if coplanar {z} else if z_for(b,&plane.layer)>z {z+separation} else {z-separation};
    if pz>1e-8 {return Err("Modeled return plane lies above the board; reduce layer separation".into())}
    let m=mesh(plane,&path.points,frequency,copper_um,if coplanar {lateral} else {separation},margin,contact_radius)?;
    let (volts,it,residual)=solve(&m)?;
    let currents:Vec<C>=m.edges.iter().map(|e|(volts[e.a]-volts[e.b])*e.y).collect();
    let mut kx=vec![C::default();m.points.len()];let mut ky=kx.clone();
    let mut nx=vec![0u8;m.points.len()];let mut ny=nx.clone();
    for (e,&i) in m.edges.iter().zip(&currents) {
        let horizontal=e.b-e.a==1;
        let (ks,ns)=if horizontal {(&mut kx,&mut nx)} else {(&mut ky,&mut ny)};
        ks[e.a]+=i;ks[e.b]+=i;ns[e.a]+=1;ns[e.b]+=1;
    }
    let mut density=Vec::with_capacity(m.points.len());let mut density_peak=0f64;
    let factor=amps.abs()/(m.pitch*1e-3);
    for i in 0..m.points.len() {
        if !m.active[i] {density.push("null".to_owned());continue}
        let x=if nx[i]>0 {kx[i].scale(1./nx[i] as f64)} else {C::default()};
        let y=if ny[i]>0 {ky[i].scale(1./ny[i] as f64)} else {C::default()};
        let k=(x.norm2()+y.norm2()).sqrt()*factor;density_peak=density_peak.max(k);
        density.push(format!("{k:.4}"));
    }
    let start=path.points[0];let end=*path.points.last().unwrap();
    let mut lo=[f64::INFINITY;2];let mut hi=[f64::NEG_INFINITY;2];
    for p in &path.points {for k in 0..2 {lo[k]=lo[k].min(p[k]);hi[k]=hi[k].max(p[k]);}}
    // Keep the observation window fixed across frequency sweeps. The full
    // connected sheet contributes to B, including current outside this window.
    let pad=((hi[0]-lo[0]).max(hi[1]-lo[1])*0.16).max(height*2.).max(separation*3.).max(2.);
    for k in 0..2 {lo[k]-=pad;hi[k]+=pad;}
    let mut wires:Vec<(V,V,C)>=m.edges.iter().zip(&currents)
        .filter(|(_,i)|i.norm2()>1e-18)
        .map(|(e,&i)|(at(m.points[e.a],pz),at(m.points[e.b],pz),i.scale(amps))).collect();
    // These connections are hypothetical contacts, including the short mesh snap.
    wires.push((at(end,z),at(end,pz),ONE.scale(amps)));
    wires.push((at(end,pz),at(m.points[m.source],pz),ONE.scale(amps)));
    wires.push((at(m.points[m.sink],pz),at(start,pz),ONE.scale(amps)));
    wires.push((at(start,pz),at(start,z),ONE.scale(amps)));
    let (w,h)=(72usize,48usize);let mut fvals=Vec::new();let mut cvals=Vec::new();let mut diffs=Vec::new();
    let mut fp=0f64;let mut cp=0f64;
    for j in 0..h {for i in 0..w {
        let p=[lo[0]+(hi[0]-lo[0])*i as f64/(w-1) as f64,lo[1]+(hi[1]-lo[1])*j as f64/(h-1) as f64,height];
        let mut f=[0.;3];
        for q in path.points.windows(2) {add(&mut f,wire(at(q[0],z),at(q[1],z),p,amps));}
        let fm=dot(f,f).sqrt();let mut re=f;let mut im=[0.;3];
        for &(a,b,current) in &wires {
            let unit=wire(a,b,p,1.);
            for k in 0..3 {re[k]+=unit[k]*current.re;im[k]+=unit[k]*current.im;}
        }
        let cm=(dot(re,re)+dot(im,im)).sqrt();fp=fp.max(fm);cp=cp.max(cm);
        fvals.push(fm);cvals.push(cm);diffs.push(cm-fm);
    }}
    let nums=|v:&[f64]|v.iter().map(|n|format!("{n:.4}")).collect::<Vec<_>>().join(",");
    let d= m.pitch*0.5;
    Ok(format!("{{\"status\":\"distributed\",\"coplanar\":{coplanar},\"lateralScale\":{lateral},\"return\":null,\"links\":[{},{}],\"traceZ\":{z},\"planeZ\":{pz},\"probeZ\":{height},\"frequency\":{frequency},\"iterations\":{it},\"residual\":{residual},\"pitch\":{},\"densityPeak\":{density_peak},\"activeCells\":{},\"length\":{},\"returnLength\":null,\"area\":null,\"unsupported\":[],\"bounds\":[{},{},{},{}],\"width\":{w},\"height\":{h},\"forwardPeak\":{fp},\"combinedPeak\":{cp},\"forward\":[{}],\"combined\":[{}],\"difference\":[{}],\"density\":{{\"width\":{},\"height\":{},\"bounds\":[{},{},{},{}],\"values\":[{}]}}}}",
        m.links[0],m.links[1],m.pitch,m.active.iter().filter(|&&v|v).count(),
        path.points.windows(2).map(|q|dist(q[0],q[1])).sum::<f64>(),
        lo[0],lo[1],hi[0],hi[1],nums(&fvals),nums(&cvals),nums(&diffs),
        m.w,m.h,m.origin[0]-d,m.origin[1]-d,m.origin[0]+(m.w-1) as f64*m.pitch+d,
        m.origin[1]+(m.h-1) as f64*m.pitch+d,density.join(",")))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn rectangle()->Plane {
        Plane {net:"GND".into(),layer:"B.Cu".into(),
            polygons:vec![vec![[0.,0.],[8.,0.],[8.,4.],[0.,4.]]]}
    }
    #[test]
    fn dc_conserves_current_and_ac_concentrates_under_trace() {
        let path=[[1.,2.],[7.,2.]];
        let dc=mesh(&rectangle(),&path,0.,35.,0.5,8.,2.).unwrap();
        let ac=mesh(&rectangle(),&path,100_000.,35.,0.5,8.,2.).unwrap();
        let concentration=|m:&Mesh| {
            let (v,_,r)=solve(m).unwrap();assert!(r<1e-5);
            let mut near=0.;let mut all=0.;
            for e in &m.edges {
                let i=((v[e.a]-v[e.b])*e.y).norm2().sqrt();
                let mid=[(m.points[e.a][0]+m.points[e.b][0])*0.5,(m.points[e.a][1]+m.points[e.b][1])*0.5];
                all+=i;if line_dist(mid,path[0],path[1])<0.6 {near+=i;}
            }
            near/all
        };
        assert!(concentration(&ac)>concentration(&dc));
    }
    #[test]
    fn stitched_hole_seam_is_not_a_slot() {
        let p=Plane {net:"GND".into(),layer:"B.Cu".into(),polygons:vec![vec![
            [0.,0.],[10.,0.],[10.,10.],[0.,10.],[0.,0.],
            [3.,3.],[3.,7.],[7.,7.],[7.,3.],[3.,3.],[0.,0.]
        ]]};
        let g=GridCopper::new(&p,[0.,0.],0.5,21,21);
        assert!(g.clear_move([1.,1.5],[2.,1.5]));
        assert!(!g.clear_move([2.5,5.],[3.5,5.]));
        assert!(!copper([5.,5.],&p));
    }
    #[test]
    fn contact_search_reaches_past_a_nearer_island() {
        let plane=Plane {net:"GND".into(),layer:"B.Cu".into(),polygons:vec![
            vec![[0.,0.],[4.,0.],[4.,6.],[0.,6.]],
            vec![[7.,0.],[12.,0.],[12.,6.],[7.,6.]]
        ]};
        // More than 256 nodes on the left are closer to the start, but
        // only the right island connects to the other end of the trace.
        let path=[[4.1,3.],[10.,3.]];
        let m=mesh(&plane,&path,0.,35.,1.6,12.,3.).unwrap();
        assert!((m.links[1]-2.9).abs()<1e-8);
        assert!(mesh(&plane,&path,0.,35.,1.6,12.,2.8).is_err());
    }
    #[test]
    fn short_trace_uses_distinct_nearby_contacts() {
        let plane=Plane {net:"GND".into(),layer:"B.Cu".into(),
            polygons:vec![vec![[0.,0.],[18.,0.],[18.,18.],[0.,18.]]]};
        let path=[[8.95,9.],[9.05,9.]];
        let m=mesh(&plane,&path,0.,35.,1.6,12.,2.).unwrap();
        assert_ne!(m.source,m.sink);
        assert_eq!(m.links,[0.,0.]);
        let total=dist(path[0],m.points[m.sink])+dist(path[1],m.points[m.source]);
        assert!((total-0.15).abs()<1e-8);
        assert!(mesh(&plane,&[[-2.01,9.],[1.,9.]],0.,35.,1.6,12.,2.).is_err());
    }
    #[test]
    fn rejects_disconnected_contacts() {
        let p=Plane {net:"GND".into(),layer:"B.Cu".into(),polygons:vec![
            vec![[0.,0.],[3.,0.],[3.,4.],[0.,4.]],
            vec![[5.,0.],[8.,0.],[8.,4.],[5.,4.]]
        ]};
        assert!(mesh(&p,&[[1.,2.],[7.,2.]],0.,35.,1.6,8.,2.).is_err());
    }
    #[test]
    fn coplanar_return_requires_explicit_contact_allowance() {
        let pcb=r#"(kicad_pcb (general (thickness 1.6))
          (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
          (segment (start -6.38 2) (end -2.89 8) (layer "B.Cu") (net "SIGNAL"))
          (zone (net "GND") (layer "B.Cu")
            (filled_polygon (layer "B.Cu") (pts (xy 0 0)(xy 10 0)(xy 10 10)(xy 0 10)))))"#;
        let b=board(pcb).unwrap();let ps=paths(&b);
        assert!(analyze(&b,&ps,0,0,1.,1.,0.,0.,35.,12.,0.5,2.).is_err());
        let result=analyze(&b,&ps,0,0,1.,1.,0.,100_000.,35.,12.,0.5,8.).unwrap();
        assert!(result.contains("\"coplanar\":true"));
        assert!(result.contains("\"traceZ\":-1.6,\"planeZ\":-1.6"));
    }
}
