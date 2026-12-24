/* RetroView 0.5.1: standalone flat-earth perspective scenery viewer.
 * C89 + POSIX + Xlib. Map protocol compatible with RetroMap X11F.
 */
#define _POSIX_C_SOURCE 200112L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <errno.h>
#include <signal.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/types.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/select.h>
#include <netinet/in.h>
#include <netdb.h>
#include <pthread.h>
#ifndef HEADLESS
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/keysym.h>
#endif

#define PI 3.14159265358979323846
#define R 6378137.0
#define MAXPAY (4UL*1024*1024)
#define MAXLAT 85.05112878
#define CLIPMAX 2048
#define NSTYLE 22
#define OBJSTYLE 15
#define TERRAIN_SHADES 9
typedef struct { float x,y,z; } Pt;
typedef struct { double x,y,z; } Vec;
typedef struct { unsigned int start; unsigned short n,cell,range; unsigned char style,area; float x0,y0,x1,y1; } Face;
typedef struct { unsigned int start,count; Pt center; unsigned char shade; } Group;
typedef struct {
    Pt *p; Face *f; unsigned int np,nf,pc,fc;
    double x,y,span; unsigned long records;
    double *heights; Group *groups; int grid,dem; unsigned int ngroups,last_ground,object_faces,objects,first_object;
} Scene;
typedef struct { double x,y,h,yaw,pitch,far; } Camera;
typedef struct { Camera c; double sy,cy,sp,cp,fx,fy,tx,ty; int w,h; } View;
static const char *host="127.0.0.1";
static int port=8765, resolution=3072, grid_size=32,legacy_map=0,lod=1,adaptive=1,request_objects=1,plane_ordering=1;
static double lat0=43.75,lon0=-79.58,tile_span=50000,scale0,originx,originy;
static const double widths[NSTYLE]={0,1.5,4,1.5,3.5,7,10,15,20,5,3,0,45,18,8};
/* Ground-distance limits in metres (0 = unlimited except the far plane).
 * Keep in sync with scenery.py's SCENELOD limits; the server preclips to
 * these distances plus the cache movement allowance. */
static const double detail_range[NSTYLE]={0,4500,0,450,5000,1600,3500,8000,0,650,500,0,0,1800,1200};
static double reload_margin(void) { return lod? (tile_span*.06<350?tile_span*.06:350) : tile_span*.18; }
static const int order[]={0,1,2,3,4,10,9,5,6,7,8,14,13,12};
static char failure[256];
static double radians(double a) { return a*PI/180; }
static double degrees(double a) { return a*180/PI; }
static double clamp(double a,double l,double h) { return a<l?l:a>h?h:a; }
static double mercy(double lat) { return R*log(tan(PI/4+radians(lat)/2)); }
static void init_coords(void) { scale0=cos(radians(lat0)); originx=R*radians(lon0); originy=mercy(lat0); }
static void geo(double x,double y,double *lat,double *lon) {
    *lon=degrees((originx+x/scale0)/R);
    *lat=degrees(2*atan(exp((originy+y/scale0)/R))-PI/2);
}
static void drop(Scene *s) { if(s) { free(s->p); free(s->f); free(s->heights); free(s->groups); free(s); } }
static int reserve(void **p,unsigned int *cap,unsigned int count,size_t size) {
    void *q; unsigned int n;
    if(count<=*cap) return 1;
    n=*cap?*cap:1024;
    while(n<count) { if(n>4000000U) return 0; n*=2; }
    q=realloc(*p,(size_t)n*size); if(!q) return 0;
    *p=q; *cap=n; return 1;
}
static int face(Scene *s,Pt *p,int n,int k,int area) {
    Face *f; int i;
    if(n<3 || n>255) return 0;
    if(!reserve((void **)&s->p,&s->pc,s->np+n,sizeof(Pt)) ||
       !reserve((void **)&s->f,&s->fc,s->nf+1,sizeof(Face))) return 0;
    f=&s->f[s->nf++]; f->start=s->np; f->n=n; f->style=k; f->area=area; f->cell=65535; f->range=0;
    f->x0=f->x1=(float)p[0].x; f->y0=f->y1=(float)p[0].y;
    for(i=0;i<n;i++) {
        s->p[s->np++]=p[i];
        if(p[i].x<f->x0) f->x0=(float)p[i].x;
        if(p[i].x>f->x1) f->x1=(float)p[i].x;
        if(p[i].y<f->y0) f->y0=(float)p[i].y;
        if(p[i].y>f->y1) f->y1=(float)p[i].y;
    }
    return 1;
}
static int same(Pt a,Pt b) { return a.x==b.x && a.y==b.y; }
/* Joined road strip: segment quads with bevel join triangles on both
 * sides. All geometry is generated once, in world metres, not per frame. */
static int strip(Scene *s,Pt *p,int n,int k) {
    int i,have=0; double dx,dy,len,w=widths[k]/2,ox,oy;
    Pt q[4],prev[2],at;
    for(i=1;i<n;i++) {
        dx=p[i].x-p[i-1].x; dy=p[i].y-p[i-1].y; len=sqrt(dx*dx+dy*dy);
        if(len<1e-8) continue;
        ox=-dy*w/len; oy=dx*w/len;
        q[0].z=q[1].z=q[2].z=q[3].z=0;
        q[0].x=p[i-1].x+ox; q[0].y=p[i-1].y+oy;
        q[1].x=p[i-1].x-ox; q[1].y=p[i-1].y-oy;
        q[2].x=p[i].x-ox; q[2].y=p[i].y-oy;
        q[3].x=p[i].x+ox; q[3].y=p[i].y+oy;
        if(!face(s,q,4,k,0)) return 0;
        if(have) {
            Pt t[3]; t[0]=at; t[1]=prev[0]; t[2]=q[0];
            if((t[1].x!=t[2].x||t[1].y!=t[2].y)&&!face(s,t,3,k,0)) return 0;
            t[1]=prev[1]; t[2]=q[1]; if((t[1].x!=t[2].x||t[1].y!=t[2].y)&&!face(s,t,3,k,0)) return 0;
        }
        at=p[i]; prev[0]=q[3]; prev[1]=q[2]; have=1;
    }
    return 1;
}
static int u16(const unsigned char *p) { return p[0]+256*p[1]; }
static int readall(int fd,void *p,size_t n) {
    ssize_t m; unsigned char *b=p;
    while(n) { m=recv(fd,b,n,0); if(m<0&&errno==EINTR) continue; if(m<=0) return 0; b+=m;n-=m; }
    return 1;
}
static int sendall(int fd,const char *b,size_t n) {
    ssize_t m; while(n) { m=send(fd,b,n,0); if(m<0&&errno==EINTR) continue; if(m<=0) return 0;b+=m;n-=m; } return 1;
}
static int line(int fd,char *b,size_t n) {
    size_t i; for(i=0;i+1<n;i++) { if(!readall(fd,b+i,1)) return 0; if(b[i]=='\n') { b[i]=0; return 1; } } return 0;
}
static int connect_map(void) {
    struct hostent *h; struct sockaddr_in sa; int fd,flags,err,rc; socklen_t elen; struct timeval tv; fd_set wfds;
    h=gethostbyname(host); if(!h || h->h_addrtype!=AF_INET || h->h_length!=4) return -1;
    fd=socket(AF_INET,SOCK_STREAM,0); if(fd<0) return -1;
    memset(&sa,0,sizeof sa); sa.sin_family=AF_INET; sa.sin_port=htons((unsigned short)port);
    memcpy(&sa.sin_addr,h->h_addr_list[0],4);
    tv.tv_sec=60; tv.tv_usec=0; setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&tv,sizeof tv); setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&tv,sizeof tv);
    flags=fcntl(fd,F_GETFL,0);
    if(flags<0||fcntl(fd,F_SETFL,flags|O_NONBLOCK)<0){close(fd);return -1;}
    rc=connect(fd,(struct sockaddr *)&sa,sizeof sa);
    if(rc<0) {
        if(errno!=EINPROGRESS||fd>=FD_SETSIZE){close(fd);return -1;}
        FD_ZERO(&wfds);FD_SET(fd,&wfds);tv.tv_sec=10;tv.tv_usec=0;
        rc=select(fd+1,NULL,&wfds,NULL,&tv);elen=sizeof err;
        if(rc<=0||getsockopt(fd,SOL_SOCKET,SO_ERROR,&err,&elen)<0||err){close(fd);return -1;}
    }
    if(fcntl(fd,F_SETFL,flags)<0){close(fd);return -1;}
    return fd;
}
/* Wire map coordinates are Mercator pixels. Convert to a common local
 * tangent-plane scale so camera motion is continuous across downloads. */
static int decode(Scene *s,const unsigned char *b,size_t len,int version,double step,int res) {
    size_t i=0; int op,k,n,j,x,y,skip; Pt a[255]; 
    while(i<len) {
        op=b[i++]; if(op==0) return i==len;
        if(op==1) {
            if(len-i<2) return 0;
            k=b[i++]; n=b[i++]; if(k<1||k>11||n<2||len-i<(size_t)n*4) return 0;
            for(j=0;j<n;j++) {
                x=u16(b+i); y=u16(b+i+2); i+=4;
                if(x>=res||y>=res) return 0;
                a[j].x=s->x+(x-res*0.5)*step;
                a[j].y=s->y+(res*0.5-y)*step; a[j].z=0;
            }
            s->records++;
            if(k==11||k>=NSTYLE) continue;
            if((k==1||k==2)&&n>=4&&same(a[0],a[n-1])) {
                if(!face(s,a,n-1,k,1)) return 0;
            } else if(!strip(s,a,n,k)) return 0;
        } else {
            if(op==2) skip=5;
            else if(op==3&&version>=2) skip=6;
            else if(op==4&&version>=3) skip=7;
            else return 0;
            if(len-i<(size_t)skip) return 0;
            n=b[i+skip-1]; i+=skip;
            if(n<1||len-i<(size_t)n) return 0;
            i+=n;
        }
    }
    return 0;
}
static Scene *fetch_map(double x,double y) {
    Scene *s=NULL; unsigned char *b=NULL; int fd=-1,v; unsigned long n;
    double lat,lon,step,span; char cmd[256],hdr[256];
    geo(x,y,&lat,&lon);
    if(fabs(lat)>MAXLAT||fabs(lon)>180) { strcpy(failure,"Camera outside map bounds"); return NULL; }
    span=tile_span*cos(radians(lat))/scale0;
    step=tile_span/resolution;
    fd=connect_map(); if(fd<0) { strcpy(failure,"Cannot connect to map server"); goto end; }
    sprintf(cmd,"MAP %.8f %.8f %.2f %d %d X11F\n",lat,lon,span,resolution,resolution);
    if(!sendall(fd,cmd,strlen(cmd))||!line(fd,hdr,sizeof hdr)) { strcpy(failure,"No reply from map server"); goto end; }
    if(sscanf(hdr,"OK %d %lu",&v,&n)!=2||v<1||v>4||n<1||n>MAXPAY) {
        snprintf(failure,sizeof failure,"Server: %.230s",hdr); goto end;
    }
    b=malloc((size_t)n); s=calloc(1,sizeof *s);
    if(!b||!s||!readall(fd,b,(size_t)n)) { strcpy(failure,"Incomplete map or out of memory"); drop(s);s=NULL;goto end; }
    s->x=x;s->y=y;s->span=tile_span;
    if(!decode(s,b,(size_t)n,v,step,resolution)) { strcpy(failure,"Invalid map display list or too much geometry");drop(s);s=NULL; }
end:
    if(fd>=0) close(fd);
    free(b); return s;
}
/* SCENE1: terrain vertex heights in signed centimetres, followed by
 * polygons grouped by terrain triangle. Every overlay lies on its triangle. */
static int rankface(const void *a,const void *b) {
    const Face *f=a,*g=b; int i,fa=0,fb=0;
    if(f->cell!=g->cell)return (int)f->cell-(int)g->cell;
    for(i=0;i<(int)(sizeof order/sizeof order[0]);i++){
        if(order[i]==f->style)fa=i;
        if(order[i]==g->style)fb=i;
    }
    if(fa!=fb)return fa-fb;
    return (int)g->area-(int)f->area;
}
static double s32cm(const unsigned char *p) {
    unsigned long u=(unsigned long)p[0]+((unsigned long)p[1]<<8)+((unsigned long)p[2]<<16)+((unsigned long)p[3]<<24);
    if(u>=2147483648UL)return -(4294967296.0-(double)u)/100;
    return u/100.0;
}
static double interp(Scene *s,int cell,double gx,double gy) {
    int n=s->grid,ix=(cell/2)%n,iy=cell/2/n,j=iy*(n+1)+ix;
    double u=gx-ix,v=gy-iy,sw=s->heights[j],se=s->heights[j+1],nw=s->heights[j+n+1],ne=s->heights[j+n+2];
    if(!(cell&1))return sw+(se-sw)*u+(ne-se)*v;
    return sw+(ne-nw)*u+(nw-sw)*v;
}
/* Barycentric height on the same triangle used by the scene compiler.
 * Epsilon permits at most wire quantisation error along the edges. */
static int triangle_height(const Pt *p,double x,double y,double eps,double *z) {
    double bx=p[1].x-p[0].x,by=p[1].y-p[0].y,cx=p[2].x-p[0].x,cy=p[2].y-p[0].y;
    double dx=x-p[0].x,dy=y-p[0].y,d=bx*cy-by*cx;
    double wb=dx*cy-dy*cx,wc=bx*dy-by*dx,wa=d-wb-wc;
    if(d<=0 || wa< -eps*(fabs(cx-bx)+fabs(cy-by)) ||
       wb< -eps*(fabs(cx)+fabs(cy)) || wc< -eps*(fabs(bx)+fabs(by)))return 0;
    *z=(wa*p[0].z+wb*p[1].z+wc*p[2].z)/d;return 1;
}
/* Usually the observer remains on the same triangle over many frames.
 * Search bounding boxes only when it crosses an edge or reloads scenery. */
static double adaptive_ground(Scene *s,double x,double y) {
    unsigned int i,j;Face *f;double z,eps=.02+1e-7*(fabs(x)+fabs(y));
    x=clamp(x,s->x-s->span/2,s->x+s->span/2);
    y=clamp(y,s->y-s->span/2,s->y+s->span/2);
    if(s->last_ground<s->ngroups) {
        f=&s->f[s->groups[s->last_ground].start];
        if(triangle_height(s->p+f->start,x,y,eps,&z))return z;
    }
    for(i=0;i<s->ngroups;i++){
        j=s->groups[i].start;f=&s->f[j];
        if(x<f->x0-eps||x>f->x1+eps||y<f->y0-eps||y>f->y1+eps)continue;
        if(triangle_height(s->p+f->start,x,y,eps,&z)){s->last_ground=i;return z;}
    }
    return 0;
}
static double ground_at(Scene *s,double x,double y) {
    double gx,gy;int i,j,cell;
    if(!s||!s->grid)return 0;
    if(s->grid<0)return adaptive_ground(s,x,y);
    gx=clamp((x-s->x+s->span/2)/s->span*s->grid,0,s->grid);
    gy=clamp((y-s->y+s->span/2)/s->span*s->grid,0,s->grid);
    i=(int)gx;j=(int)gy;if(i==s->grid)i--;if(j==s->grid)j--;
    cell=2*(j*s->grid+i)+(gy-j>gx-i);
    return interp(s,cell,gx,gy);
}
static Pt meshpt(Scene *s,int x,int y) {
    Pt p; p.x=s->x+s->span*(x/(double)s->grid-.5);
    p.y=s->y+s->span*(y/(double)s->grid-.5);
    p.z=s->heights[y*(s->grid+1)+x];return p;
}
static int convex_ring(Pt *p,int n) {
    int i,sign=0,k;double cross;
    for(i=0;i<n;i++){
        Pt a=p[i],b=p[(i+1)%n],c=p[(i+2)%n];
        cross=((double)b.x-a.x)*((double)c.y-b.y)-((double)b.y-a.y)*((double)c.x-b.x);
        if(fabs(cross)<1e-7)continue;
        k=cross>0?1:-1;if(sign&&k!=sign)return 0;sign=k;
    }
    return sign!=0;
}
static int decode_scene(Scene *s,const unsigned char *b,size_t len) {
    unsigned int count,ng,i,cell;int n,k,j,x,y,ix,iy;size_t at=4;
    double gx,gy,dx,dy,dz,light,area;Pt p[255],a,c,d;Group *g;
    if(len<8)return 0;
    s->grid=u16(b);s->dem=u16(b+2);n=s->grid;
    if(n<4||n>112||s->dem>2)return 0;
    count=(n+1)*(n+1);ng=2*n*n;s->ngroups=ng;
    if(len-at<4*count)return 0;
    s->heights=malloc(count*sizeof(double));s->groups=calloc(ng,sizeof(Group));
    if(!s->heights||!s->groups)return 0;
    for(i=0;i<count;i++){s->heights[i]=s32cm(b+at);at+=4;if(fabs(s->heights[i])>12000)return 0;}
    /* Ground faces have the same vertex ordering and diagonal as the server. */
    for(cell=0;cell<ng;cell++){
        ix=(cell/2)%n;iy=(cell/2)/n;
        a=meshpt(s,ix,iy);c=meshpt(s,ix+1,iy+1);
        d=(cell&1)?meshpt(s,ix,iy+1):meshpt(s,ix+1,iy);
        p[0]=a;p[1]=(cell&1)?c:d;p[2]=(cell&1)?d:c;
        if(!face(s,p,3,0,0))return 0;
        s->f[s->nf-1].cell=cell;
        g=&s->groups[cell];
        g->center.x=(a.x+c.x+d.x)/3;g->center.y=(a.y+c.y+d.y)/3;g->center.z=(a.z+c.z+d.z)/3;
        dx=(p[1].y-a.y)*(p[2].z-a.z)-(p[1].z-a.z)*(p[2].y-a.y);
        dy=(p[1].z-a.z)*(p[2].x-a.x)-(p[1].x-a.x)*(p[2].z-a.z);
        dz=(p[1].x-a.x)*(p[2].y-a.y)-(p[1].y-a.y)*(p[2].x-a.x);
        light=(-.45*dx+.45*dy+.77*dz)/sqrt(dx*dx+dy*dy+dz*dz);
        g->shade=(unsigned char)clamp(4+(light-.77)*12,0,TERRAIN_SHADES-1);
    }
    while(at+2<=len) {
        cell=u16(b+at);at+=2;
        if(cell==65535){
            if(at!=len)return 0;
            qsort(s->f,s->nf,sizeof(Face),rankface);
            for(i=0;i<s->nf;i++){
                g=&s->groups[s->f[i].cell];if(!g->count)g->start=i;g->count++;
            }
            return 1;
        }
        if(cell>=ng||len-at<2)return 0;
        k=b[at++];j=b[at++];if(k<1||k>=OBJSTYLE||k==11||j<3||len-at<(size_t)j*4)return 0;
        ix=(cell/2)%n;iy=(cell/2)/n;
        for(i=0;i<(unsigned int)j;i++){
            x=u16(b+at);y=u16(b+at+2);at+=4;
            gx=x*n/65535.0;gy=y*n/65535.0;
            /* Quantization at cell boundaries permits at most one unit error. */
            if(gx<ix-.003||gx>ix+1.003||gy<iy-.003||gy>iy+1.003||
                ((cell&1)?gx-ix>gy-iy+.004:gy-iy>gx-ix+.004))return 0;
            p[i].x=s->x+s->span*(x/65535.0-.5);
            p[i].y=s->y+s->span*(y/65535.0-.5);
            p[i].z=interp(s,cell,gx,gy);
        }
        area=0;for(i=0;i<(unsigned int)j;i++){unsigned int q=(i+1)%j;area+=(p[i].x-p[0].x)*(p[q].y-p[0].y)-(p[i].y-p[0].y)*(p[q].x-p[0].x);}
        if(fabs(area)<1e-8)continue;
        if(s->records>=100000UL||!face(s,p,j,k,!convex_ring(p,j)))return 0;
        s->f[s->nf-1].cell=cell;s->records++;
    }
    return 0;
}
/* SCENE2: shared quantised XY/elevation vertices, indexed CCW triangles,
 * then cell-indexed overlay records with triangle-local XY coordinates. */
static int decode_mesh(Scene *s,const unsigned char *b,size_t len,int objects,double wire_span) {
    unsigned int nv,ng,i,j,k,cell,n,idx;size_t at=6;
    Pt *vertices=NULL,p[255],t[3];double z,area,dx,dy,dz,light,eps,ax,ay,bx,by;
    Group *g;int ok=0;
    if(len<8)return 0;
    nv=u16(b);ng=u16(b+2);s->dem=u16(b+4);
    if(nv<3||ng<1||ng>50000||s->dem>2||len-at<8UL*nv+6UL*ng+2)return 0;
    s->grid=-1;s->ngroups=ng;
    vertices=malloc(nv*sizeof(Pt));s->groups=calloc(ng,sizeof(Group));
    if(!vertices||!s->groups)goto end;
    for(i=0;i<nv;i++){
        vertices[i].x=s->x+s->span*(u16(b+at)/65535.0-.5);
        vertices[i].y=s->y+s->span*(u16(b+at+2)/65535.0-.5);
        z=s32cm(b+at+4);at+=8;
        if(fabs(z)>12000)goto end;
        vertices[i].z=z;
    }
    for(cell=0;cell<ng;cell++){
        for(i=0;i<3;i++){idx=u16(b+at);at+=2;if(idx>=nv)goto end;t[i]=vertices[idx];}
        dx=(t[1].y-t[0].y)*(t[2].z-t[0].z)-(t[1].z-t[0].z)*(t[2].y-t[0].y);
        dy=(t[1].z-t[0].z)*(t[2].x-t[0].x)-(t[1].x-t[0].x)*(t[2].z-t[0].z);
        dz=(t[1].x-t[0].x)*(t[2].y-t[0].y)-(t[1].y-t[0].y)*(t[2].x-t[0].x);
        if(dz<=0||!face(s,t,3,0,0))goto end;
        s->f[s->nf-1].cell=cell;g=&s->groups[cell];
        g->center.x=(t[0].x+t[1].x+t[2].x)/3;g->center.y=(t[0].y+t[1].y+t[2].y)/3;
        g->center.z=(t[0].z+t[1].z+t[2].z)/3;
        light=(-.45*dx+.45*dy+.77*dz)/sqrt(dx*dx+dy*dy+dz*dz);
        g->shade=(unsigned char)clamp(4+(light-.77)*12,0,TERRAIN_SHADES-1);
    }
    free(vertices);vertices=NULL;
    while(at+2<=len){
        cell=u16(b+at);at+=2;
        if(cell==65535){
            if(objects){
                unsigned int count,jj,range;
                double ratio=s->span/wire_span;
                if(len-at<4||wire_span<=0)goto end;
                count=u16(b+at);s->objects=u16(b+at+2);at+=4;
                if(count>12000||s->objects>count)goto end;
                for(jj=0;jj<count;jj++){
                    if(len-at<4)goto end;
                    k=b[at++];n=b[at++];range=u16(b+at);at+=2;
                    if(k<OBJSTYLE||k>=NSTYLE||n<3||!range||range>30000||len-at<12*n)goto end;
                    for(i=0;i<n;i++){
                        double x=s32cm(b+at)*ratio,y=s32cm(b+at+4)*ratio;
                        z=s32cm(b+at+8);at+=12;
                        if(fabs(x)>s->span/2+.1||fabs(y)>s->span/2+.1||fabs(z)>12000)goto end;
                        p[i].x=s->x+x;p[i].y=s->y+y;p[i].z=z;
                    }
                    if(!face(s,p,n,k,1))goto end;
                    s->f[s->nf-1].range=range;
                }
                s->object_faces=count;
            }
            if(at!=len)goto end;
            qsort(s->f,s->nf,sizeof(Face),rankface);
            s->first_object=s->nf-s->object_faces;
            for(i=0;i<s->first_object;i++){
                g=&s->groups[s->f[i].cell];if(!g->count)g->start=i;g->count++;
            }
            ok=1;goto end;
        }
        if(cell>=ng||len-at<2)goto end;
        k=b[at++];n=b[at++];
        if(k<1||k>=OBJSTYLE||k==11||n<3||len-at<4*n)goto end;
        for(i=0;i<3;i++)t[i]=s->p[s->f[cell].start+i];
        ax=s->f[cell].x0;ay=s->f[cell].y0;bx=s->f[cell].x1-ax;by=s->f[cell].y1-ay;
        eps=(bx+by)/65535.0+.02+1e-7*(fabs(s->x)+fabs(s->y));
        for(i=0;i<n;i++){
            p[i].x=ax+bx*u16(b+at)/65535.0;
            p[i].y=ay+by*u16(b+at+2)/65535.0;at+=4;
            if(!triangle_height(t,p[i].x,p[i].y,eps,&z))goto end;
            p[i].z=z;
        }
        area=0;for(i=0;i<n;i++){j=(i+1)%n;area+=(p[i].x-p[0].x)*(p[j].y-p[0].y)-(p[i].y-p[0].y)*(p[j].x-p[0].x);}
        if(fabs(area)<1e-8)continue;
        if(s->records>=100000UL||!face(s,p,n,k,!convex_ring(p,n)))goto end;
        s->f[s->nf-1].cell=cell;s->records++;
    }
end:
    free(vertices);return ok;
}

static int decode_adaptive(Scene *s,const unsigned char *b,size_t len) {
    return decode_mesh(s,b,len,0,s->span);
}

static Scene *fetch(double x,double y) {
    Scene *s=NULL;unsigned char *b=NULL;int fd=-1,version;unsigned long n;
    double lat,lon,span;char cmd[256],hdr[256];
    if(legacy_map)return fetch_map(x,y);
    geo(x,y,&lat,&lon);
    if(fabs(lat)>MAXLAT||fabs(lon)>180){strcpy(failure,"Camera outside map bounds");return NULL;}
    span=tile_span*cos(radians(lat))/scale0;
    fd=connect_map();if(fd<0){strcpy(failure,"Cannot connect to map server");goto end;}
    sprintf(cmd,"%s %.8f %.8f %.2f %d\n",adaptive?(request_objects?"SCENEB":"SCENEMR"):lod?"SCENELOD":"SCENE",lat,lon,span,grid_size);
    if(!sendall(fd,cmd,strlen(cmd))||!line(fd,hdr,sizeof hdr)){strcpy(failure,"No SCENE response");goto end;}
    if(!strncmp(hdr,"ERR expected MAP",16)){
        if(lod){strcpy(failure,adaptive?(request_objects?"Server needs SCENEB update (or use --no-buildings)":"Server needs SCENEMR update (or use --uniform)"):"Server needs SCENELOD update (or use --full-detail)");goto end;}
        close(fd);return fetch_map(x,y);
    }
    if(sscanf(hdr,"SCENE%d %lu",&version,&n)!=2||version!=(adaptive?(request_objects?3:2):1)||n<8||n>MAXPAY){snprintf(failure,sizeof failure,"Server: %.230s",hdr);goto end;}
    s=calloc(1,sizeof *s);b=malloc((size_t)n);
    if(!s||!b||!readall(fd,b,(size_t)n)){strcpy(failure,"Incomplete scene or out of memory");drop(s);s=NULL;goto end;}
    s->x=x;s->y=y;s->span=tile_span;
    if(!(version==3?decode_mesh(s,b,(size_t)n,1,span):version==2?decode_adaptive(s,b,(size_t)n):decode_scene(s,b,(size_t)n))){strcpy(failure,"Invalid SCENE geometry");drop(s);s=NULL;}
end:
    if(fd>=0)close(fd);
    free(b);return s;
}
static void view_init(View *v,Camera c,int w,int h) {
    v->c=c;v->w=w;v->h=h;
    v->sy=sin(radians(c.yaw));v->cy=cos(radians(c.yaw));
    v->sp=sin(radians(c.pitch));v->cp=cos(radians(c.pitch));
    v->fx=v->fy=(w/2.0)/tan(radians(35));
    v->tx=w/2.0/v->fx;v->ty=h/2.0/v->fy;
}
static Vec transform(View *v,Pt p) {
    Vec a; double x=p.x-v->c.x,y=p.y-v->c.y,f=x*v->sy+y*v->cy;
    a.x=x*v->cy-y*v->sy; a.y=(p.z-v->c.h)*v->cp+f*v->sp;
    a.z=f*v->cp+(v->c.h-p.z)*v->sp; return a;
}
static double distance(View *v,Vec a,int plane) {
    switch(plane) {
    case 0:return a.z-1.0;
    case 1:return v->c.far-a.z;
    case 2:return a.x+v->tx*a.z;
    case 3:return -a.x+v->tx*a.z;
    case 4:return a.y+v->ty*a.z;
    default:return -a.y+v->ty*a.z;
    }
}
/* Clip in camera space before dividing; supports a concave closed ring,
 * where paired boundary edges cancel under the even-odd fill rule. */
static int project(View *v,const Pt *p,int n,Pt *out) {
    Vec buf[2][CLIPMAX],*a=buf[0],*b=buf[1],*tmp,l,r,q; int i,j,m,k; unsigned int code,all=63,any=0;
    double dl,dr,t;
    if(n<3||n>255) return 0;
    for(i=0;i<n;i++) {
        a[i]=transform(v,p[i]); code=0;
        for(k=0;k<6;k++) if(distance(v,a[i],k)<0) code|=1U<<k;
        all&=code;any|=code;
    }
    if(all) return 0;
    for(k=0;k<6;k++) {
        if(!(any&(1U<<k))) continue;
        m=0; l=a[n-1]; dl=distance(v,l,k);
        for(i=0;i<n;i++) {
            r=a[i];dr=distance(v,r,k);
            if((dl>=0)!=(dr>=0)) {
                t=dl/(dl-dr); q.x=l.x+t*(r.x-l.x);q.y=l.y+t*(r.y-l.y);q.z=l.z+t*(r.z-l.z);
                if(m>=CLIPMAX) return 0;
                b[m++]=q;
            }
            if(dr>=0) { if(m>=CLIPMAX) return 0; b[m++]=r; }
            l=r;dl=dr;
        }
        if(m<3) return 0;
        tmp=a;a=b;b=tmp;n=m;
    }
    j=0;
    for(i=0;i<n;i++) {
        out[j].x=clamp(v->w/2.0+v->fx*a[i].x/a[i].z,0,v->w-1);
        out[j].y=clamp(v->h/2.0-v->fy*a[i].y/a[i].z,0,v->h-1); out[j].z=a[i].z;
        j++;
    }
    return j;
}
static int detail_visible(View *v,Face *f) {
    double limit,dx,dy;
    if(f->style>=OBJSTYLE)limit=f->range;
    else if(!lod || !(limit=detail_range[f->style]))return 1;
    if(!limit)return 1;
    dx=v->c.x<f->x0?f->x0-v->c.x:v->c.x>f->x1?v->c.x-f->x1:0;
    dy=v->c.y<f->y0?f->y0-v->c.y:v->c.y>f->y1?v->c.y-f->y1:0;
    return dx*dx+dy*dy<=limit*limit;
}
static int visible(View *v,Face *f) {
    double r=v->c.far*1.6+fabs(v->c.h);
    return detail_visible(v,f) && !(f->x1<v->c.x-r||f->x0>v->c.x+r||f->y1<v->c.y-r||f->y0>v->c.y+r);
}
static int object_front(View *v,Scene *s,Face *f) {
    Pt *p=s->p+f->start;double nx,ny,nz,dx,dy,dz,ax,ay,az,bx,by,bz;
    if(f->style<OBJSTYLE)return 1;
    if(f->style==OBJSTYLE)return v->c.h>=p[0].z;
    ax=p[1].x-p[0].x;ay=p[1].y-p[0].y;az=p[1].z-p[0].z;
    bx=p[2].x-p[0].x;by=p[2].y-p[0].y;bz=p[2].z-p[0].z;
    nx=ay*bz-az*by;ny=az*bx-ax*bz;nz=ax*by-ay*bx;
    dx=v->c.x-p[0].x;dy=v->c.y-p[0].y;dz=v->c.h-p[0].z;
    return nx*dx+ny*dy+nz*dz>=0;
}
/* Building/terrain ordering. Keep the established terrain group order
 * (ground plus draped roads), but constrain each object face to a gap
 * between terrain groups. Plane tests use actual 3D points; clipped
 * screen bounds and a small bin grid keep comparisons inexpensive. */
#define ORDER_BINS 16
#define ORDER_NB (ORDER_BINS*ORDER_BINS)
#define ORDER_EPS .05
#define ORDER_MAX_REFS 1000000U
typedef struct {
    unsigned int id,gap,start,n;
    double depth;
    float z0,z1;
    int x0,y0,x1,y1;
} DrawItem;
typedef struct {
    double x,y,z,nx,ny,nz;
    int side;
} OrderPlane;
typedef struct { int x,y; } ScreenPt;
typedef struct {
    DrawItem *land,*obj;
    ScreenPt *screen;
    OrderPlane *planes;
    unsigned short *refs;
    unsigned int *seen;
    unsigned int lcap,ocap,pcap,rcap,scap,xycap,nxy,nland,nobj;
    unsigned int pairs,behind,front,moved,conflicts;
} DrawOrder;

static double plane_dist(const OrderPlane *p,double x,double y,double z) {
    return (x-p->x)*p->nx+(y-p->y)*p->ny+(z-p->z)*p->nz;
}
/* Normalise by largest component rather than using a square root.
 * Camera side zero means no strict separation can be inferred. */
static OrderPlane order_plane(View *v,const Pt *p,int n) {
    OrderPlane r;double ax,ay,az,bx,by,bz,m,d;int i;
    memset(&r,0,sizeof r);r.x=p[0].x;r.y=p[0].y;r.z=p[0].z;
    for(i=1;i+1<n;i++){
        ax=p[i].x-r.x;ay=p[i].y-r.y;az=p[i].z-r.z;
        bx=p[i+1].x-r.x;by=p[i+1].y-r.y;bz=p[i+1].z-r.z;
        r.nx=ay*bz-az*by;r.ny=az*bx-ax*bz;r.nz=ax*by-ay*bx;
        m=fabs(r.nx);if(fabs(r.ny)>m)m=fabs(r.ny);if(fabs(r.nz)>m)m=fabs(r.nz);
        if(m>1e-10){
            r.nx/=m;r.ny/=m;r.nz/=m;
            /* Be conservative if a future object is not quite planar. */
            for(i=1;i<n;i++)
                if(fabs(plane_dist(&r,p[i].x,p[i].y,p[i].z))>ORDER_EPS)return r;
            d=plane_dist(&r,v->c.x,v->c.y,v->c.h);
            r.side=d>ORDER_EPS?1:d< -ORDER_EPS?-1:0;
            return r;
        }
    }
    return r;
}
/* +1: all vertices on observer side (touching permitted).
 * -1: all on opposite side. 0: coplanar, straddling or unknown. */
static int plane_side(const OrderPlane *plane,const Pt *p,int n) {
    int i,pos=0,neg=0;double d;
    if(!plane->side)return 0;
    for(i=0;i<n;i++){
        d=plane->side*plane_dist(plane,p[i].x,p[i].y,p[i].z);
        if(d>ORDER_EPS)pos=1;else if(d< -ORDER_EPS)neg=1;
        if(pos&&neg)return 0;
    }
    return pos?1:neg?-1:0;
}
static int depth_compare(const void *a,const void *b) {
    const DrawItem *x=a,*y=b;
    if(x->depth>y->depth)return -1;
    if(x->depth<y->depth)return 1;
    return x->id<y->id?-1:x->id>y->id?1:0;
}
static int gap_compare(const void *a,const void *b) {
    const DrawItem *x=a,*y=b;
    if(x->gap!=y->gap)return x->gap<y->gap?-1:1;
    return depth_compare(a,b);
}
static int screen_overlap(const DrawItem *a,const DrawItem *b) {
    return !(a->x1<b->x0||a->x0>b->x1||a->y1<b->y0||a->y0>b->y1);
}
static int item_bounds(DrawOrder *o,DrawItem *a,const Pt *p,int n,int save_shape) {
    int i,x,y;
    a->start=o->nxy;a->n=n;
    if(save_shape){
        if(!reserve((void **)&o->screen,&o->xycap,o->nxy+n,sizeof(ScreenPt)))return 0;
        for(i=0;i<n;i++){
            o->screen[o->nxy].x=(int)(p[i].x+.5);
            o->screen[o->nxy++].y=(int)(p[i].y+.5);
        }
    }
    a->x0=a->x1=(int)(p[0].x+.5);a->y0=a->y1=(int)(p[0].y+.5);
    a->z0=a->z1=p[0].z;
    for(i=1;i<n;i++){
        x=(int)(p[i].x+.5);y=(int)(p[i].y+.5);
        if(x<a->x0)a->x0=x;
        if(x>a->x1)a->x1=x;
        if(y<a->y0)a->y0=y;
        if(y>a->y1)a->y1=y;
        if(p[i].z<a->z0)a->z0=p[i].z;
        if(p[i].z>a->z1)a->z1=p[i].z;
    }
    return 1;
}
/* Integer tests use the same rounded screen coordinates sent to Xlib.
 * Reject false bounding-box overlaps before imposing plane constraints.
 * Works with concave building roofs as well as convex terrain triangles. */
static long screen_cross(ScreenPt a,ScreenPt b,ScreenPt p) {
    return (long)(b.x-a.x)*(p.y-a.y)-(long)(b.y-a.y)*(p.x-a.x);
}
static int screen_inside(const ScreenPt *p,unsigned int n,ScreenPt q) {
    unsigned int i,j=n-1;int inside=0;long cross;
    for(i=0;i<n;j=i++){
        if((p[i].y>q.y)!=(p[j].y>q.y)){
            cross=screen_cross(p[j],p[i],q);
            if((p[i].y>p[j].y&&cross>0)||(p[i].y<p[j].y&&cross<0))inside=!inside;
        }
    }
    return inside;
}
static int on_segment(ScreenPt a,ScreenPt b,ScreenPt p) {
    return ((a.x<=p.x&&p.x<=b.x)||(b.x<=p.x&&p.x<=a.x)) &&
           ((a.y<=p.y&&p.y<=b.y)||(b.y<=p.y&&p.y<=a.y));
}
static int edges_cross(ScreenPt a,ScreenPt b,ScreenPt c,ScreenPt d) {
    long x=screen_cross(a,b,c),y=screen_cross(a,b,d),z,w;
    if(!x&&on_segment(a,b,c))return 1;
    if(!y&&on_segment(a,b,d))return 1;
    if((x<0&&y<0)||(x>0&&y>0))return 0;
    z=screen_cross(c,d,a);w=screen_cross(c,d,b);
    if(!z&&on_segment(c,d,a))return 1;
    if(!w&&on_segment(c,d,b))return 1;
    return ((x<0&&y>0)||(x>0&&y<0))&&((z<0&&w>0)||(z>0&&w<0));
}
static int shapes_overlap(const DrawOrder *o,const DrawItem *a,const DrawItem *b) {
    const ScreenPt *p=o->screen+a->start,*q=o->screen+b->start;
    unsigned int i,j,ip,jp;
    /* Interior vertices and intersecting edges cover overlap, with
     * coincident/touching edges conservatively included. */
    for(i=0;i<a->n;i++)if(screen_inside(q,b->n,p[i]))return 1;
    for(j=0;j<b->n;j++)if(screen_inside(p,a->n,q[j]))return 1;
    for(i=0,ip=a->n-1;i<a->n;ip=i++)for(j=0,jp=b->n-1;j<b->n;jp=j++)
        if(edges_cross(p[ip],p[i],q[jp],q[j]))return 1;
    return a->x0==b->x0&&a->x1==b->x1&&a->y0==b->y0&&a->y1==b->y1;
}
static Face *terrain_face(Scene *s,unsigned int id) {
    return &s->f[s->groups[id].start];
}
static unsigned int centroid_gap(const DrawItem *land,unsigned int n,double depth) {
    unsigned int a=0,b=n,m;
    while(a<b){m=a+(b-a)/2;if(land[m].depth>=depth)a=m+1;else b=m;}
    return a;
}
/* +1 => terrain must precede object, -1 => terrain must follow it.
 * Depth intervals are valid only for overlapping screen projections.
 * The second plane test helps when the terrain plane cuts through the
 * extended object (such as a vertical wall rooted on a slope). */
static int terrain_order(Scene *s,const DrawItem *land,const DrawItem *obj,
                         const OrderPlane *lp,const OrderPlane *op) {
    Face *f;int side;
    f=&s->f[obj->id];
    side=plane_side(lp,s->p+f->start,f->n);
    if(side)return side;
    if(land->z0>obj->z1+ORDER_EPS)return 1;
    if(obj->z0>land->z1+ORDER_EPS)return -1;
    f=terrain_face(s,land->id);
    return -plane_side(op,s->p+f->start,f->n);
}
static int bin_x(View *v,int x) {
    int b=(int)((long)x*ORDER_BINS/v->w);return b<0?0:b>=ORDER_BINS?ORDER_BINS-1:b;
}
static int bin_y(View *v,int y) {
    int b=(int)((long)y*ORDER_BINS/v->h);return b<0?0:b>=ORDER_BINS?ORDER_BINS-1:b;
}
/* Number of terrain groups to paint before an object. If the existing
 * terrain order has incompatible requirements, retain the known
 * occluder rather than painting the building through a hill. */
static unsigned int choose_gap(unsigned int old,unsigned int lo,unsigned int hi) {
    if(lo>hi)return hi;
    return old<lo?lo:old>hi?hi:old;
}
static void constrain_pair(Scene *s,DrawOrder *o,DrawItem *obj,const OrderPlane *op,
                           unsigned int i,unsigned int *lo,unsigned int *hi) {
    int side;
    if(!screen_overlap(&o->land[i],obj)||!shapes_overlap(o,&o->land[i],obj))return;
    o->pairs++;
    side=terrain_order(s,&o->land[i],obj,&o->planes[i],op);
    if(side>0){if(*lo<i+1)*lo=i+1;o->behind++;}
    if(side<0){if(*hi>i)*hi=i;o->front++;}
}
/* All buffers are retained across frames. A 16x16 screen index limits
 * pairs to nearby projected bounds, not all terrain x all objects. */
static int constrain_order(View *v,Scene *s,DrawOrder *o) {
    unsigned int counts[ORDER_NB],off[ORDER_NB+1],next[ORDER_NB];
    unsigned int i,j,b,k,lo,hi,old,n=o->nland;int x,y,x0,x1,y0,y1,indexed=1;
    OrderPlane op;DrawItem *a;Face *f;
    if(!n||!o->nobj)return 1;
    if(!reserve((void **)&o->planes,&o->pcap,n,sizeof(OrderPlane)))return 0;
    memset(counts,0,sizeof counts);
    for(i=0;i<n;i++){
        a=&o->land[i];f=terrain_face(s,a->id);
        o->planes[i]=order_plane(v,s->p+f->start,f->n);
        x0=bin_x(v,a->x0);x1=bin_x(v,a->x1);y0=bin_y(v,a->y0);y1=bin_y(v,a->y1);
        for(y=y0;y<=y1;y++)for(x=x0;x<=x1;x++)counts[y*ORDER_BINS+x]++;
    }
    off[0]=0;
    for(b=0;b<ORDER_NB;b++){off[b+1]=off[b]+counts[b];next[b]=off[b];}
    /* Fall back to the exact same tests with a linear scan if the
     * index would be too large or cannot be allocated. */
    if(n>65535||off[ORDER_NB]>ORDER_MAX_REFS||
       !reserve((void **)&o->refs,&o->rcap,off[ORDER_NB],sizeof(unsigned short))||
       !reserve((void **)&o->seen,&o->scap,n,sizeof(unsigned int)))indexed=0;
    if(indexed){
        memset(o->seen,0,n*sizeof(unsigned int));
        for(i=0;i<n;i++){
            a=&o->land[i];
            x0=bin_x(v,a->x0);x1=bin_x(v,a->x1);y0=bin_y(v,a->y0);y1=bin_y(v,a->y1);
            for(y=y0;y<=y1;y++)for(x=x0;x<=x1;x++){
                b=y*ORDER_BINS+x;o->refs[next[b]++]=(unsigned short)i;
            }
        }
    }
    for(j=0;j<o->nobj;j++){
        a=&o->obj[j];f=&s->f[a->id];op=order_plane(v,s->p+f->start,f->n);
        old=a->gap;lo=0;hi=n;
        if(indexed){
            x0=bin_x(v,a->x0);x1=bin_x(v,a->x1);y0=bin_y(v,a->y0);y1=bin_y(v,a->y1);
            for(y=y0;y<=y1;y++)for(x=x0;x<=x1;x++){
                b=y*ORDER_BINS+x;
                for(k=off[b];k<off[b+1];k++){
                    i=o->refs[k];
                    if(o->seen[i]==j+1)continue;
                    o->seen[i]=j+1;constrain_pair(s,o,a,&op,i,&lo,&hi);
                }
            }
        }else for(i=0;i<n;i++)constrain_pair(s,o,a,&op,i,&lo,&hi);
        if(lo>hi)o->conflicts++;
        a->gap=choose_gap(old,lo,hi);
        if(a->gap!=old)o->moved++;
    }
    return 1;
}
static void free_order(DrawOrder *o) {
    free(o->land);free(o->obj);free(o->planes);free(o->refs);free(o->seen);free(o->screen);
    memset(o,0,sizeof *o);
}
static int build_order(View *v,Scene *s,int objects,int planes,DrawOrder *o) {
    unsigned int i,j;int n;Pt tmp[CLIPMAX],center;Face *f;Group *g;DrawItem *a;
    o->nxy=o->nland=o->nobj=o->pairs=o->behind=o->front=o->moved=o->conflicts=0;
    if(!reserve((void **)&o->land,&o->lcap,s->ngroups,sizeof(DrawItem)) ||
       (objects&&!reserve((void **)&o->obj,&o->ocap,s->object_faces,sizeof(DrawItem))))return 0;
    for(i=0;i<s->ngroups;i++){
        g=&s->groups[i];if(!g->count)continue;f=terrain_face(s,i);
        if(!visible(v,f)||(n=project(v,s->p+f->start,f->n,tmp))<3)continue;
        a=&o->land[o->nland++];a->id=i;a->depth=transform(v,g->center).z;
        if(!item_bounds(o,a,tmp,n,planes&&objects&&s->object_faces))return 0;
    }
    if(objects)for(i=0;i<s->object_faces;i++){
        f=&s->f[s->first_object+i];
        if(!visible(v,f)||!object_front(v,s,f)||(n=project(v,s->p+f->start,f->n,tmp))<3)continue;
        center.x=center.y=center.z=0;
        for(j=0;j<f->n;j++){Pt p=s->p[f->start+j];center.x+=p.x;center.y+=p.y;center.z+=p.z;}
        center.x/=f->n;center.y/=f->n;center.z/=f->n;
        a=&o->obj[o->nobj++];a->id=s->first_object+i;a->depth=transform(v,center).z;
        if(!item_bounds(o,a,tmp,n,planes&&objects&&s->object_faces))return 0;
    }
    if(o->nland)qsort(o->land,o->nland,sizeof(DrawItem),depth_compare);
    for(i=0;i<o->nobj;i++)o->obj[i].gap=centroid_gap(o->land,o->nland,o->obj[i].depth);
    if(planes&&!constrain_order(v,s,o))return 0;
    if(o->nobj)qsort(o->obj,o->nobj,sizeof(DrawItem),gap_compare);
    return 1;
}
/* Regression scenes for the two important inversions: flat terrain
 * incorrectly overpainting a house, and a nearer hill that would
 * incorrectly be painted behind a building. Both use the real
 * projection, overlap index, plane tests and final insertion gaps. */
static int order_selftest(void) {
    Scene *s;DrawOrder o;View v;Camera c={0,0,100,0,10,2500};
    Pt flat[3]={{-150,50,0},{150,50,0},{0,650,0}};
    Pt hill[3]={{-200,200,20},{200,200,20},{0,2000,500}};
    Pt roof[4]={{-15,430,18},{15,430,18},{15,470,18},{-15,470,18}};
    int test,i,ok=1;unsigned int old,newgap;Pt *p;
    memset(&o,0,sizeof o);view_init(&v,c,640,480);
    for(test=0;test<2;test++){
        s=calloc(1,sizeof *s);if(!s){ok=0;break;}
        s->groups=calloc(1,sizeof(Group));s->ngroups=1;
        p=test?hill:flat;
        if(!s->groups||!face(s,p,3,0,0)||!face(s,roof,4,OBJSTYLE,1)){drop(s);ok=0;break;}
        s->groups[0].start=0;s->groups[0].count=1;
        for(i=0;i<3;i++){s->groups[0].center.x+=p[i].x/3;s->groups[0].center.y+=p[i].y/3;s->groups[0].center.z+=p[i].z/3;}
        s->first_object=1;s->object_faces=1;s->f[1].range=2000;
        if(!build_order(&v,s,1,0,&o)||o.nland!=1||o.nobj!=1){drop(s);ok=0;break;}
        old=o.obj[0].gap;
        if(!build_order(&v,s,1,1,&o)||o.nland!=1||o.nobj!=1){drop(s);ok=0;break;}
        newgap=o.obj[0].gap;
        if(old!=(unsigned int)test||newgap!=(unsigned int)(1-test)||o.moved!=1||o.conflicts||o.pairs!=1||o.behind!=(unsigned int)(1-test)||o.front!=(unsigned int)test){
            fprintf(stderr,"Plane ordering regression %d: old=%u new=%u pairs=%u moved=%u conflicts=%u\n",
                    test,old,newgap,o.pairs,o.moved,o.conflicts);
            ok=0;
        }
        drop(s);
    }
    if(choose_gap(3,4,2)!=2||choose_gap(0,3,4)!=3||choose_gap(5,3,4)!=4)ok=0;
    {
        ScreenPt pts[6]={{0,0},{10,0},{0,10},{7,7},{12,7},{7,12}};
        DrawItem a,b;DrawOrder temp;
        memset(&a,0,sizeof a);memset(&b,0,sizeof b);memset(&temp,0,sizeof temp);
        a.n=b.n=3;b.start=3;a.x1=a.y1=10;b.x0=b.y0=7;b.x1=b.y1=12;temp.screen=pts;
        if(!screen_overlap(&a,&b)||shapes_overlap(&temp,&a,&b))ok=0;
        pts[3].x=2;pts[3].y=2;if(!shapes_overlap(&temp,&a,&b))ok=0;
    }

    free_order(&o);return ok;
}
static unsigned long count_visible(Scene *s,View *v) {
    unsigned int i; unsigned long n=0; Pt p[CLIPMAX];
    for(i=0;i<s->nf;i++) if(visible(v,&s->f[i])&&object_front(v,s,&s->f[i])&&project(v,s->p+s->f[i].start,s->f[i].n,p)>0) n++;
    return n;
}
static int selftest(void) {
    Scene *s=calloc(1,sizeof *s); Camera c={0,0,50,0,25,1200}; View v; Pt p[CLIPMAX];
    unsigned char data[]={1,5,3, 0,8,0,8, 0,8,0,7, 0,9,0,7, 0};
    Pt quad[4]={{-10,-50,0},{10,-50,0},{10,200,0},{-10,200,0}}; Pt behind[4]={{-1,-500,0},{1,-500,0},{1,-450,0},{-1,-450,0}};
    int n,i; if(!s) return 1;
    if(!decode(s,data,sizeof data,3,1,4096)||s->nf!=4||decode(s,data,sizeof data-1,3,1,4096)) { drop(s);return 1; }
    view_init(&v,c,640,480); n=project(&v,quad,4,p);
    if(n<3||project(&v,behind,4,p)!=0) { drop(s);return 1; }
    for(i=0;i<n;i++) if(!(p[i].x>=0&&p[i].x<640&&p[i].y>=0&&p[i].y<480)) {drop(s);return 1;}
    drop(s);
    {
        unsigned char b[106]; unsigned int j;
        memset(b,0,sizeof b);b[0]=4;b[2]=1;
        /* 25 heights of 100m, no overlays. */
        for(j=0;j<25;j++){b[4+j*4]=16;b[5+j*4]=39;}
        b[104]=b[105]=255;
        s=calloc(1,sizeof *s);if(!s)return 1;s->span=1000;
        if(!decode_scene(s,b,sizeof b)||s->nf!=32||fabs(ground_at(s,0,0)-100)>1e-5){drop(s);return 1;}
        c.h=150;view_init(&v,c,640,480);
        if(!count_visible(s,&v)){drop(s);return 1;}
        drop(s);
    }
    {
        /* Two triangles covering a square, with heights rising 100m east.
         * One draped triangular overlay. */
        unsigned char b[]={
          4,0,2,0,1,0,
          0,0,0,0,0,0,0,0,
          255,255,0,0,16,39,0,0,
          255,255,255,255,16,39,0,0,
          0,0,255,255,0,0,0,0,
          0,0,1,0,2,0, 0,0,2,0,3,0,
          0,0,8,3, 0,0,0,0, 255,255,0,0, 255,255,255,255,
          255,255
        };
        s=calloc(1,sizeof *s);if(!s)return 1;s->span=1000;
        if(!decode_adaptive(s,b,sizeof b)||s->ngroups!=2||s->records!=1||
           fabs(ground_at(s,-250,250)-25)>1e-5||
           fabs(ground_at(s,250,-250)-75)>1e-5||
           fabs(ground_at(s,0,0)-50)>1e-5){drop(s);return 1;}
        drop(s);
        s=calloc(1,sizeof *s);if(!s)return 1;s->span=1000;
        if(decode_adaptive(s,b,sizeof b-1)){drop(s);return 1;}
        drop(s);
        {
            unsigned char ext[]={1,0,1,0,15,3,188,2,
                0,0,0,0,16,39,0,0,32,78,0,0,
                16,39,0,0,16,39,0,0,32,78,0,0,
                0,0,0,0,32,78,0,0,32,78,0,0};
            unsigned char packet[sizeof b+sizeof ext];
            memcpy(packet,b,sizeof b);memcpy(packet+sizeof b,ext,sizeof ext);
            s=calloc(1,sizeof *s);if(!s)return 1;s->span=1000;
            if(!decode_mesh(s,packet,sizeof packet,1,1000)||s->objects!=1||
               s->object_faces!=1||s->first_object!=3||
               s->f[s->first_object].range!=700||
               fabs(s->p[s->f[s->first_object].start].z-200)>1e-5){drop(s);return 1;}
            drop(s);
            s=calloc(1,sizeof *s);if(!s)return 1;s->span=1000;
            if(decode_mesh(s,packet,sizeof packet-1,1,1000)){drop(s);return 1;}
            drop(s);
        }
        b[38]=255; /* Invalid vertex index in first triangle. */
        s=calloc(1,sizeof *s);if(!s)return 1;s->span=1000;
        if(decode_adaptive(s,b,sizeof b)){drop(s);return 1;}
        drop(s);
    }
    {
        Face f;memset(&f,0,sizeof f);f.y0=1000;f.y1=1100;
        f.style=9;if(detail_visible(&v,&f))return 1;
        f.style=5;if(!detail_visible(&v,&f))return 1;
        f.x0=3000;f.x1=3100;f.style=5;if(detail_visible(&v,&f))return 1;
        f.style=8;if(!detail_visible(&v,&f))return 1;
        f.style=9;v.c.x=3050;v.c.y=1050;if(!detail_visible(&v,&f))return 1;
        lod=0;v.c.x=v.c.y=0;if(!detail_visible(&v,&f))return 1;
        lod=1;if(reload_margin()>350)return 1;
    }
    if(!order_selftest())return 1;
    puts("geometry, terrain, building decoder, clipping, LOD and plane ordering tests OK");return 0;
}

#ifndef HEADLESS
static Display *dpy; static Window win; static Pixmap back; static GC gc; static Atom wmdelete;
static int sw=640,sh=480,quit=0,dirty=1,help=1,wire=0;
static unsigned long colors[NSTYLE],sky,ground,ink,panel,haze,terrain_color[TERRAIN_SHADES];
static int depth;
static Scene *scene;
static Camera cam={0,0,100,0,28,1200};
static double speed=25,render_ms=0,drawn=0;
static unsigned int mask=0x77fe;
static int buildings_on=1;
static char status[256]="Starting...";
static int key[10]; /* forward/back, left/right turn, strafe, up/down, pitch */
static pthread_mutex_t lock=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cond=PTHREAD_COND_INITIALIZER;
static int stopping,job,busy,ready;
static double jobx,joby,lasttry;
static Scene *result;
static char result_error[256];
static double now(void) { struct timeval t;gettimeofday(&t,NULL);return t.tv_sec+t.tv_usec/1e6; }
static void *worker(void *unused) {
    double x,y; Scene *s; (void)unused;
    pthread_mutex_lock(&lock);
    for(;;) {
        while(!job&&!stopping) pthread_cond_wait(&cond,&lock);
        if(stopping) break;
        x=jobx;y=joby;job=0;
        pthread_mutex_unlock(&lock);
        s=fetch(x,y);
        pthread_mutex_lock(&lock);
        if(stopping) { drop(s);break; }
        result=s; if(!s) snprintf(result_error,sizeof result_error,"%s",failure);
        ready=1; busy=0;
    }
    pthread_mutex_unlock(&lock);return NULL;
}
static int start_fetch(int force) {
    int started=0; double t=now();
    pthread_mutex_lock(&lock);
    if(!busy&&!ready&&(force||t-lasttry>2)) {
        jobx=cam.x;joby=cam.y;job=1;busy=1;lasttry=t;started=1;
        pthread_cond_signal(&cond);
    }
    pthread_mutex_unlock(&lock);
    if(started) {strcpy(status,"Loading scenery...");dirty=1;}
    return started;
}
static void poll_fetch(void) {
    pthread_mutex_lock(&lock);
    if(ready) {
        if(result) {
            drop(scene);scene=result;result=NULL;
            if(scene->nf&&!scene->grid) qsort(scene->f,scene->nf,sizeof(Face),rankface);
            snprintf(status,sizeof status,"%s %u terrain / %lu overlays / %u bldgs | %.1f km | %s",scene->grid<0?"MR":"grid",scene->ngroups,scene->records,scene->objects,cam.far/1000,scene->dem==1?"DEM":scene->dem==2?"demo":"flat");
        } else {snprintf(status,sizeof status,"%s (R retries)",result_error);lasttry=now();}
        ready=0;dirty=1;
    }
    pthread_mutex_unlock(&lock);
}
static unsigned long col(const char *name,unsigned long fallback) {
    XColor a,b;
    if(XAllocNamedColor(dpy,DefaultColormap(dpy,DefaultScreen(dpy)),name,&a,&b)) return a.pixel;
    return fallback;
}
static void palette(void) {
    int i; unsigned long black=BlackPixel(dpy,DefaultScreen(dpy)),white=WhitePixel(dpy,DefaultScreen(dpy));
    const char *names[NSTYLE]={"#a4b98b","#638b4c","#4689bb","#c7b48e","#55504a","#bfb5a3","#d9c8a8","#e7c47b","#e7aa63","#a89e90","#bbb5a7","#000000","#60646a","#98938b","#858983","#a9a8a2","#ddd7c9","#b8b1a4","#8d8880","#c8c6bc","#758c9a","#dddddb"};
    const char *shades[TERRAIN_SHADES]={"#63764f","#708458","#7e9065","#8b9e73","#9bad84","#a7b891","#b4c49c","#bfcea8","#cbd8b5"};
    for(i=0;i<NSTYLE;i++) colors[i]=col(names[i],i==2?black:white);
    for(i=0;i<TERRAIN_SHADES;i++)terrain_color[i]=col(shades[i],white);
    sky=col("#a3c7e2",white);ground=col("#9bad84",white);haze=col("#bac4a4",white);ink=white;panel=col("#263329",black);
}
static void fill(unsigned long c,int x,int y,int w,int h) {
    if(w<=0||h<=0)return;
    XSetForeground(dpy,gc,c);XFillRectangle(dpy,back,gc,x,y,(unsigned)w,(unsigned)h);
}
static void label(int x,int y,const char *s) {
    XSetForeground(dpy,gc,ink);XDrawString(dpy,back,gc,x,y,s,(int)strlen(s));
}
static void polygon(View *v,Face *f) {
    Pt out[CLIPMAX]; XPoint p[CLIPMAX+1];int i,n;
    if(!visible(v,f))return;
    n=project(v,scene->p+f->start,f->n,out);
    if(n<3)return;
    for(i=0;i<n;i++){p[i].x=(short)(out[i].x+0.5);p[i].y=(short)(out[i].y+0.5);}
    if(wire) {p[n]=p[0];XDrawLines(dpy,back,gc,p,n+1,CoordModeOrigin);}
    else XFillPolygon(dpy,back,gc,p,n,f->area?Complex:Convex,CoordModeOrigin);
    drawn++;
}
static DrawOrder frame_order;
static int frame_planes=0;
static void draw_mesh(View *v) {
    DrawOrder *o=&frame_order;unsigned int i,j,k=0;int colid;
    Group *g;Face *f;
    frame_planes=plane_ordering;
    if(!build_order(v,scene,buildings_on,plane_ordering,o)){
        frame_planes=0;
        /* Under memory pressure, retain centroid painting. */
        if(!build_order(v,scene,buildings_on,0,o))return;
    }
    for(i=0;i<=o->nland;i++){
        while(k<o->nobj&&o->obj[k].gap==i){
            f=&scene->f[o->obj[k++].id];
            XSetForeground(dpy,gc,colors[f->style]);polygon(v,f);
        }
        if(i==o->nland)break;
        g=&scene->groups[o->land[i].id];colid=-1;
        for(j=g->start;j<g->start+g->count;j++){
            f=&scene->f[j];
            if(f->style && (!(mask&(1U<<f->style))||!detail_visible(v,f)))continue;
            if(colid!=f->style){
                XSetForeground(dpy,gc,f->style?colors[f->style]:terrain_color[g->shade]);colid=f->style;
            }
            polygon(v,f);
        }
    }
}
static void render(void) {
    View v; int horizon,k=-1,i; unsigned int f; double lat,lon,t=now();char b[256];
    { Camera c=cam;c.h+=ground_at(scene,cam.x,cam.y);view_init(&v,c,sw,sh); }
    horizon=(int)clamp(sh/2.0-v.fy*tan(radians(cam.pitch)),0,sh);
    fill(sky,0,0,sw,sh);
    fill(haze,0,horizon,sw,sh-horizon);
    /* Far cutoff is reflected by a muted ground strip at the horizon. */
    if(!scene||!scene->grid) fill(ground,0,(int)clamp(horizon+v.fy*cam.h/(cam.far+1),0,sh),sw,sh-(int)clamp(horizon+v.fy*cam.h/(cam.far+1),0,sh));
    drawn=0;
    if(scene&&scene->grid) draw_mesh(&v);
    else if(scene) {
        for(f=0;f<scene->nf;f++) {
            Face *p=&scene->f[f];i=p->style;
            if(!(mask&(1U<<i)))continue;
            if(i!=k){XSetForeground(dpy,gc,colors[i]);k=i;}
            polygon(&v,p);
        }
    }
    fill(panel,0,0,sw,35);geo(cam.x,cam.y,&lat,&lon);
    snprintf(b,sizeof b,"RETROVIEW  %.5f  %.5f   AGL %.0fm ALT %.0fm HDG %03.0f PITCH %.0f",lat,lon,cam.h,v.c.h,cam.yaw,cam.pitch);
    label(8,14,b);
    snprintf(b,sizeof b,"%.0f m/s  %.0f faces  %.0f ms  %s  |  %s",speed,drawn,render_ms,frame_planes?"plane":"centroid",status);
    label(8,29,b);
    if(help) {
        fill(panel,0,sh-36,sw,36);
        label(8,sh-21,"W/S move   A/D turn   Q/E strafe   PgUp/Dn climb   Up/Dn pitch");
        label(8,sh-6,"+/- speed   R reload   F wireframe   1-0 layers N air B bldgs P order H help   Esc quit");
    }
    XCopyArea(dpy,back,win,gc,0,0,sw,sh,0,0);
    XFlush(dpy);render_ms=(now()-t)*1000;
    dirty=0;
}
static void resize(int w,int h) {
    sw=w<1?1:w;sh=h<1?1:h;
    if(back)XFreePixmap(dpy,back);
    back=XCreatePixmap(dpy,win,sw,sh,depth);dirty=1;
}
static int held(KeySym k) {
    switch(k) {
    case XK_w:case XK_W:return 0;
    case XK_s:case XK_S:return 1;
    case XK_a:case XK_A:case XK_Left:return 2;
    case XK_d:case XK_D:case XK_Right:return 3;
    case XK_q:case XK_Q:return 4;
    case XK_e:case XK_E:return 5;
    case XK_Page_Up:return 6;
    case XK_Page_Down:return 7;
    case XK_Up:return 8;
    case XK_Down:return 9;
    default:return -1;
    }
}
static void handle(XEvent *ev) {
    KeySym k;int i;
    switch(ev->type) {
    case Expose:dirty=1;break;
    case ConfigureNotify:
        if(ev->xconfigure.width!=sw||ev->xconfigure.height!=sh)resize(ev->xconfigure.width,ev->xconfigure.height);
        break;
    case FocusOut:memset(key,0,sizeof key);break;
    case ClientMessage:if((Atom)ev->xclient.data.l[0]==wmdelete)quit=1;break;
    case KeyRelease:
        if(XPending(dpy)) {
            XEvent next;XPeekEvent(dpy,&next);
            if(next.type==KeyPress&&next.xkey.time==ev->xkey.time&&next.xkey.keycode==ev->xkey.keycode) {XNextEvent(dpy,&next);break;}
        }
        k=XLookupKeysym(&ev->xkey,0);i=held(k);if(i>=0)key[i]=0;break;
    case KeyPress:
        k=XLookupKeysym(&ev->xkey,0);i=held(k);
        if(i>=0){key[i]=1;break;}
        switch(k) {
        case XK_Escape:quit=1;break;
        case XK_r:case XK_R:start_fetch(1);break;
        case XK_f:case XK_F:wire=!wire;dirty=1;break;
        case XK_n:case XK_N:mask^=0x7000;dirty=1;break;
        case XK_b:case XK_B:buildings_on=!buildings_on;dirty=1;break;
        case XK_p:case XK_P:plane_ordering=!plane_ordering;dirty=1;break;
        case XK_h:case XK_H:help=!help;dirty=1;break;
        case XK_equal:case XK_plus:case XK_KP_Add:speed=clamp(speed*1.5,1,500);dirty=1;break;
        case XK_minus:case XK_KP_Subtract:speed=clamp(speed/1.5,1,500);dirty=1;break;
        default:if(k>=XK_0&&k<=XK_9){i=k==XK_0?10:(int)(k-XK_0);mask^=1U<<i;dirty=1;}break;
        }break;
    default:break;
    }
}
static void move_cam(double dt) {
    double f=(key[0]-key[1])*speed*dt,s=(key[5]-key[4])*speed*dt,yaw;
    int turn=key[3]-key[2],climb=key[6]-key[7],pitch=key[8]-key[9];
    if(!f&&!s&&!turn&&!climb&&!pitch)return;
    cam.yaw=fmod(cam.yaw+turn*65*dt+360,360);
    yaw=radians(cam.yaw);
    cam.x+=f*sin(yaw)+s*cos(yaw);cam.y+=f*cos(yaw)-s*sin(yaw);
    cam.h=clamp(cam.h+climb*speed*dt,2,tile_span/5);
    cam.pitch=clamp(cam.pitch+pitch*45*dt,-10,88);
    dirty=1;
}
static int run(void) {
    int sc,fd;pthread_t thread;struct timeval tv;fd_set rfds;double t,last;XEvent ev;
    dpy=XOpenDisplay(NULL);if(!dpy){fprintf(stderr,"Cannot open X display\n");return 1;}
    sc=DefaultScreen(dpy);depth=DefaultDepth(dpy,sc);
    win=XCreateSimpleWindow(dpy,RootWindow(dpy,sc),0,0,sw,sh,0,BlackPixel(dpy,sc),BlackPixel(dpy,sc));
    XStoreName(dpy,win,"RetroView 0.5.1");
    XSelectInput(dpy,win,ExposureMask|StructureNotifyMask|KeyPressMask|KeyReleaseMask|FocusChangeMask);
    wmdelete=XInternAtom(dpy,"WM_DELETE_WINDOW",False);XSetWMProtocols(dpy,win,&wmdelete,1);
    gc=XCreateGC(dpy,win,0,NULL);XSetGraphicsExposures(dpy,gc,False);XSetFillRule(dpy,gc,EvenOddRule);
    palette();resize(sw,sh);XMapWindow(dpy,win);fd=ConnectionNumber(dpy);
    if(pthread_create(&thread,NULL,worker,NULL)!=0){fprintf(stderr,"Cannot create network thread\n");XCloseDisplay(dpy);return 1;}
    start_fetch(1);last=now();
    while(!quit) {
        while(XPending(dpy)){XNextEvent(dpy,&ev);handle(&ev);}
        t=now();move_cam(clamp(t-last,0,0.25));last=t;
        poll_fetch();
        if(!scene||fabs(cam.x-scene->x)>reload_margin()||fabs(cam.y-scene->y)>reload_margin())start_fetch(0);
        if(dirty)render();
        FD_ZERO(&rfds);FD_SET(fd,&rfds);tv.tv_sec=0;tv.tv_usec=40000;select(fd+1,&rfds,NULL,NULL,&tv);
    }
    pthread_mutex_lock(&lock);stopping=1;pthread_cond_signal(&cond);pthread_mutex_unlock(&lock);
    pthread_join(thread,NULL);drop(scene);drop(result);free_order(&frame_order);
    XFreePixmap(dpy,back);XFreeGC(dpy,gc);XDestroyWindow(dpy,win);XCloseDisplay(dpy);return 0;
}
#endif

static void usage(const char *name) {
    fprintf(stderr,"Usage: %s [-h host] [-p port] [-c lat lon] [-s tile_m] [-r legacy-resolution] [-k grid] [-a altitude] [--no-buildings] [--centroid-order] [--uniform|--full-detail|--legacy-map] [-y heading] [-t pitch] [-d far_m] [-g width height] [--dump|--selftest]\n",name);
}
int main(int argc,char **argv) {
    int i,dump=0,w=640,h=480,span_set=0,pitch_set=0,grid_set=0;double alt=100,yaw=0,pitch=15,far=0;
    Scene *s;Camera c;View v;
    for(i=1;i<argc;i++){
        if(!strcmp(argv[i],"--selftest"))return selftest();
        else if(!strcmp(argv[i],"--dump"))dump=1;
        else if(!strcmp(argv[i],"-h")&&i+1<argc)host=argv[++i];
        else if(!strcmp(argv[i],"-p")&&i+1<argc)port=atoi(argv[++i]);
        else if(!strcmp(argv[i],"-c")&&i+2<argc){lat0=atof(argv[++i]);lon0=atof(argv[++i]);}
        else if(!strcmp(argv[i],"-s")&&i+1<argc){tile_span=atof(argv[++i]);span_set=1;}
        else if(!strcmp(argv[i],"-r")&&i+1<argc)resolution=atoi(argv[++i]);
        else if(!strcmp(argv[i],"-k")&&i+1<argc){grid_size=atoi(argv[++i]);grid_set=1;}
        else if(!strcmp(argv[i],"--legacy-map")){legacy_map=1;lod=0;adaptive=0;}
        else if(!strcmp(argv[i],"--full-detail")){lod=0;adaptive=0;}
        else if(!strcmp(argv[i],"--uniform"))adaptive=0;
        else if(!strcmp(argv[i],"--no-buildings"))request_objects=0;
        else if(!strcmp(argv[i],"--centroid-order"))plane_ordering=0;
        else if(!strcmp(argv[i],"-a")&&i+1<argc)alt=atof(argv[++i]);
        else if(!strcmp(argv[i],"-y")&&i+1<argc)yaw=atof(argv[++i]);
        else if(!strcmp(argv[i],"-t")&&i+1<argc){pitch=atof(argv[++i]);pitch_set=1;}
        else if(!strcmp(argv[i],"-d")&&i+1<argc)far=atof(argv[++i]);
        else if(!strcmp(argv[i],"-g")&&i+2<argc){w=atoi(argv[++i]);h=atoi(argv[++i]);}
        else {usage(argv[0]);return 1;}
    }
    if(!adaptive){if(!span_set)tile_span=lod?12000:5000;if(!grid_set)grid_size=lod?48:64;if(!lod&&!pitch_set)pitch=28;}
    if(far==0)far=tile_span*(lod?.35:.24);
    if(!(fabs(lat0)<=MAXLAT&&fabs(lon0)<=180&&port>0&&port<65536&&tile_span>=400&&tile_span<=(adaptive?200000:50000)&&
        resolution>=64&&resolution<=4096&&grid_size>=4&&grid_size<=112&&alt>=2&&alt<=tile_span*.2&&pitch>=-10&&pitch<=88&&
        far>=20&&far<=tile_span*.4&&w>=160&&w<=4096&&h>=120&&h<=4096&&fabs(yaw)<1e9)){
        usage(argv[0]);return 1;
    }
    signal(SIGPIPE,SIG_IGN);init_coords();
    c.x=c.y=0;c.h=alt;c.yaw=fmod(fmod(yaw,360)+360,360);c.pitch=pitch;c.far=far;
    if(dump) {
        s=fetch(0,0);if(!s){fprintf(stderr,"%s\n",failure);return 1;}
        c.h+=ground_at(s,c.x,c.y);view_init(&v,c,w,h);
        printf("SCENE %s, %u terrain triangles, DEM %d, ground %.2f m, span %.0f m, far %.0f m, LOD %s\n",s->grid<0?"adaptive":"uniform",s->ngroups,s->dem,ground_at(s,0,0),tile_span,far,lod?"on":"off");
        printf("%u buildings/landmarks, %u object faces\n",s->objects,s->object_faces);
        printf("%lu records, %u faces, %u vertices, %lu visible faces\n",s->records,s->nf,s->np,count_visible(s,&v));
        if(s->ngroups){
            DrawOrder o;memset(&o,0,sizeof o);
            if(!build_order(&v,s,1,plane_ordering,&o)){free_order(&o);drop(s);return 1;}
            printf("%s order: %u terrain groups, %u object faces; %u overlap pairs, %u moved, %u conflicts\n",
                   plane_ordering?"plane":"centroid",o.nland,o.nobj,o.pairs,o.moved,o.conflicts);
            free_order(&o);
        }
        drop(s);return 0;
    }
#ifndef HEADLESS
    sw=w;sh=h;cam=c;return run();
#else
    fprintf(stderr,"Headless build: use --dump or --selftest\n");return 1;
#endif
}
