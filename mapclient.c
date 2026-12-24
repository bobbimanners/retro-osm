/* RetroMap 0.5 - ANSI C / POSIX sockets / Xlib. */
#define _POSIX_C_SOURCE 200112L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <errno.h>
#include <signal.h>
#include <unistd.h>
#include <sys/types.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <netdb.h>
#include <netinet/in.h>
#ifndef HEADLESS
#include <pthread.h>
#include <spawn.h>
#include <sys/wait.h>
extern char **environ;
#include <fcntl.h>
#include <sys/select.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/keysym.h>
#endif

#define PI 3.14159265358979323846
#define EARTH 6378137.0
#define MAPMAX (4UL*1024*1024)
#define MAXLAT 85.05112878
#define FOOTER 84
#define ELEVGRID 200
#define ELEVBANDS 12
#define ELEVSHADES 7
#define ELEVNEUTRAL 3
#define ELEVTINTS (ELEVBANDS*ELEVSHADES)
#define ELEVBATCH 64
#define ALL_STYLES 0x77feU
#define SHOWN(k) ((k)==11 || (visible & (1U<<(k))))

#ifndef HEADLESS
static pthread_mutex_t launch_lock=PTHREAD_MUTEX_INITIALIZER;
#endif
static const char *host="127.0.0.1";
static int port=8765;
static int map_timeout=120; /* seconds of network inactivity; still cancellable */
static double lat=43.75,lon=-79.58,span=6000.0;
static int width=800,height=578;
static char error_text[256];
static unsigned char *payload;
static size_t payload_len;
static unsigned long lines,vertices,labels,rotated;
static int payload_version;
static long route_id;
static const char *profile="X11A";
#define FINDMAX 5
#define QUERYMAX 240
struct result { double lat,lon,span; char name[241]; };
static struct result results[FINDMAX];
static int result_count;
static unsigned int visible=ALL_STYLES;
static int labels_on=1;
static int elevation_on=0,hillshade_on=0;
static unsigned char terrain_grid[ELEVGRID*ELEVGRID];
static int terrain_nx,terrain_ny,terrain_base,terrain_step,terrain_bands,terrain_flag,terrain_valid,terrain_levels;
static char terrain_error[256];
static int uppercase_labels=0;
static int aircraft_on=0;
static int air_poll=5,air_predict=1;
static unsigned long shown_lines,shown_vertices,shown_labels;
static unsigned long class_lines[15],class_vertices[15];
static const char *class_names[]={"","parks","water","paths","rail","local","tertiary","main","motorway","service","parking","route","runway","taxiway","apron"};

/* A single worker owns the network socket, decoder state and render target.
 * The event thread owns the displayed frame and its own X GC. */
#ifndef HEADLESS
struct view {
    double lat,lon,span;
    int width,height;
    const char *profile;
    unsigned int visible;
    int labels_on,marker_on,elevation_on,hillshade_on;
    long route_id;
    double marker_lat,marker_lon;
};
enum { JOB_MAP=1, JOB_FIND, JOB_REVERSE, JOB_ROUTE, JOB_DIRECTIONS, JOB_AIR };
struct job {
    struct view view;
    unsigned long serial;
    int kind,force;
    double at_lat,at_lon,end_lat,end_lon;
    char query[QUERYMAX+1];
};
static pthread_mutex_t work_lock=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t work_cond=PTHREAD_COND_INITIALIZER;
static unsigned long serial,worker_serial;
static int stopping,pending,worker_fd=-1;
static struct job queued;
static int wakepipe[2];
static int cancelled(void)
{
    int c;
    pthread_mutex_lock(&work_lock);
    c=worker_serial!=serial || stopping;
    pthread_mutex_unlock(&work_lock);
    return c;
}
static int register_socket(int fd)
{
    int ok;
    pthread_mutex_lock(&work_lock);
    ok=worker_serial==serial && !stopping;
    if(ok) worker_fd=fd;
    pthread_mutex_unlock(&work_lock);
    return ok;
}
static void close_server(int fd)
{
    pthread_mutex_lock(&work_lock);
    if(worker_fd==fd) worker_fd=-1;
    pthread_mutex_unlock(&work_lock);
    close(fd);
}
#else
static int cancelled(void) { return 0; }
static int register_socket(int fd) { (void)fd; return 1; }
static void close_server(int fd) { close(fd); }
#endif

static int hide_keys(const char *keys)
{
    for(;*keys;keys++) {
        if(*keys>='1' && *keys<='9') visible &= ~(1U<<(*keys-'0'));
        else if(*keys=='0') visible &= ~(1U<<10);
        else if(*keys=='n'||*keys=='N') visible &= ~0x7000U;
        else if(*keys=='b' || *keys=='B') labels_on=0;
        else if(*keys!=',') return 0;
    }
    return 1;
}

static void fail(const char *s)
{
    snprintf(error_text,sizeof error_text,"%.*s",(int)sizeof(error_text)-1,s);
}
static int send_all(int fd,const char *s,size_t n)
{
    ssize_t k;
    while(n) {
        k=send(fd,s,n,0);
        if(k<0 && errno==EINTR) continue;
        if(k<=0) return 0;
        s+=k; n-=(size_t)k;
    }
    return 1;
}
static int read_all(int fd,void *p,size_t n)
{
    ssize_t k;
    unsigned char *s=(unsigned char *)p;
    while(n) {
        k=recv(fd,s,n,0);
        if(k<0 && errno==EINTR) continue;
        if(k==0) { errno=0; return 0; } /* distinguish EOF from a timeout */
        if(k<0) return 0;
        s+=k; n-=(size_t)k;
    }
    return 1;
}
static int u16(const unsigned char *p)
{
    return p[0]+256*p[1];
}

/* Rotate a byte-per-pixel monochrome glyph mask into X bitmap format.
 * Angles are clockwise in screen space, 256 units to a revolution.
 * Inverse sampling avoids holes caused by forward-mapping source pixels.
 * Do trig once per label; inner loop uses integer additions only.
 */
#define FP 1024L
static unsigned char *rotate_mask(const unsigned char *src,int sw,int sh,
    int angle,int *dw,int *dh)
{
    double theta=angle*(2.0*PI/256.0),c=cos(theta),s=sin(theta);
    long ic=(long)floor(c*FP+.5),is=(long)floor(s*FP+.5);
    long rx,ry,sx,sy;
    int x,y,u,v,stride;
    unsigned char *dst;
    *dw=(int)ceil(fabs(c)*sw+fabs(s)*sh-1e-9);
    *dh=(int)ceil(fabs(s)*sw+fabs(c)*sh-1e-9);
    stride=(*dw+7)/8;
    dst=(unsigned char *)calloc((size_t)stride,(size_t)*dh);
    if(!dst) return NULL;
    rx=((sw-1)*FP-ic*(*dw-1)-is*(*dh-1))/2;
    ry=((sh-1)*FP+is*(*dw-1)-ic*(*dh-1))/2;
    for(y=0;y<*dh;y++) {
        sx=rx; sy=ry;
        for(x=0;x<*dw;x++) {
            if(sx>=-FP/2 && sy>=-FP/2 && sx<sw*FP-FP/2 && sy<sh*FP-FP/2) {
                u=(int)((sx+FP/2)/FP); v=(int)((sy+FP/2)/FP);
                if(src[v*sw+u]) dst[y*stride+x/8]|=(unsigned char)(1U<<(x%8));
            }
            sx+=ic; sy-=is;
        }
        rx+=is; ry+=ic;
    }
    return dst;
}
static int rotation_selftest(void)
{
    /* An asymmetric 3x2 pattern, clockwise 90 and 270 degrees. */
    unsigned char src[]={1,0,1,1,0,0};
    unsigned char *dst;
    int w,h,i,ok;
    const int angles[]={0,64,128,192};
    const int widths[]={3,2,3,2};
    const int heights[]={2,3,2,3};
    const unsigned char expected[][3]={{5,1,0},{3,0,2},{4,5,0},{1,0,3}};
    for(i=0;i<4;i++) {
        dst=rotate_mask(src,3,2,angles[i],&w,&h);
        ok=dst && w==widths[i] && h==heights[i] && !memcmp(dst,expected[i],(size_t)h);
        free(dst);
        if(!ok) { fprintf(stderr,"Rotation test failed at angle %d\n",angles[i]); return 1; }
    }
    dst=rotate_mask(src,3,2,32,&w,&h);
    ok=dst && w==4 && h==4 && (dst[0]||dst[1]||dst[2]||dst[3]);
    free(dst);
    if(!ok) return 1;
    puts("Rotation tests passed (0, 45, 90, 180, 270 degrees)");
    return 0;
}

/* Decode and validate before painting; HEADLESS uses exactly the same parser. */
#ifndef HEADLESS
static void draw_line(int style,const unsigned char *p,int n);
static void draw_text(int x,int y,const unsigned char *p,int n);
static void draw_rotated_text(int x,int y,int angle,const unsigned char *p,int n);
#endif
static int decode(const unsigned char *p,size_t size,int paint)
{
    size_t at=0;
    int op,n,style,i,x,y,angle;
    unsigned int record=0;
    lines=vertices=labels=rotated=0;
    shown_lines=shown_vertices=shown_labels=0;
    memset(class_lines,0,sizeof class_lines);
    memset(class_vertices,0,sizeof class_vertices);
    while(at<size) {
        op=p[at++];
        if(((record++ & 15U)==0 || op!=1) && cancelled()) return 0;
        if(op==0) return at==size;
        if(op==1) {
            if(size-at<2) return 0;
            style=p[at++]; n=p[at++];
            if(style<1 || style>(payload_version>=5?14:payload_version>=4?11:payload_version>=3?10:8) || n<2 || size-at<(size_t)n*4) return 0;
            for(i=0;i<n;i++)
                if(u16(p+at+i*4)>=width || u16(p+at+i*4+2)>=height) return 0;
            class_lines[style]++;
            class_vertices[style]+=(unsigned long)n;
            if(SHOWN(style)) {
                shown_lines++; shown_vertices+=(unsigned long)n;
#ifndef HEADLESS
                if(paint) draw_line(style,p+at,n);
#else
                (void)paint;
#endif
            }
            at+=(size_t)n*4;
            lines++; vertices+=(unsigned long)n;
        } else if(op==2) {
            if(size-at<5) return 0;
            x=u16(p+at); y=u16(p+at+2); n=p[at+4]; at+=5;
            if(x>=width || y>=height || n<1 || size-at<(size_t)n) return 0;
#ifndef HEADLESS
            if(paint && labels_on) draw_text(x,y,p+at,n);
#endif
            at+=(size_t)n; labels++; if(labels_on) shown_labels++;
        } else if((op==3 && payload_version>=2) || (op==4 && payload_version>=3)) {
            style=0;
            if(op==4) {
                if(size-at<1) return 0;
                style=p[at++];
                if(style<1 || style>10) return 0;
            }
            if(size-at<6) return 0;
            x=u16(p+at); y=u16(p+at+2); angle=p[at+4]; n=p[at+5]; at+=6;
            if(x>=width || y>=height || n<1 || size-at<(size_t)n) return 0;
            if(labels_on && (!style || SHOWN(style))) {
                shown_labels++;
#ifndef HEADLESS
                if(paint) draw_rotated_text(x,y,angle,p+at,n);
#else
                (void)angle;
#endif
            }
            at+=(size_t)n; labels++; rotated++;
        } else return 0;
    }
    return 0;
}

static int connect_server(int seconds)
{
    int fd;
    struct hostent *he;
    struct sockaddr_in sa;
    struct timeval timeout;
    error_text[0]=0;
    he=gethostbyname(host);
    if(!he || he->h_addrtype!=AF_INET || he->h_length!=4) {
        fail("Cannot resolve server hostname"); return -1;
    }
    memset(&sa,0,sizeof sa); sa.sin_family=AF_INET;
    sa.sin_port=htons((unsigned short)port);
    memcpy(&sa.sin_addr,he->h_addr_list[0],4);
#ifndef HEADLESS
    pthread_mutex_lock(&launch_lock);
#endif
    fd=socket(AF_INET,SOCK_STREAM,0);
#ifndef HEADLESS
    if(fd>=0 && fcntl(fd,F_SETFD,FD_CLOEXEC)<0) { close(fd);fd=-1; }
    pthread_mutex_unlock(&launch_lock);
#endif
    if(fd<0) { fail("Cannot open socket"); return -1; }
    if(!register_socket(fd)) { close(fd); fail("Cancelled"); return -1; }
    timeout.tv_sec=seconds; timeout.tv_usec=0;
    setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&timeout,sizeof timeout);
    setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&timeout,sizeof timeout);
    if(connect(fd,(struct sockaddr *)&sa,sizeof sa)<0) {
        fail("Cannot connect to map server"); close_server(fd); return -1;
    }
    return fd;
}
static int read_line(int fd,char *buf,size_t size)
{
    size_t i;
    for(i=0;i+1<size;i++) {
        if(!read_all(fd,buf+i,1)) return 0;
        if(buf[i]=='\n') { buf[i]=0; return 1; }
    }
    buf[size-1]=0;
    errno=EMSGSIZE;
    return 0;
}
static int find_places(const char *query)
{
    char command[256],line[512],*name,*tab;
    int fd,i,count,used;
    size_t n=strlen(query);
    result_count=0;
    if(n==0 || n>QUERYMAX || strchr(query,'\n') || strchr(query,'\r')) {
        fail("Enter a nonempty search (max 240 bytes)"); return 0;
    }
    fd=connect_server(20);
    if(fd<0) return 0;
    snprintf(command,sizeof command,"FIND %s\n",query);
    if(!send_all(fd,command,strlen(command)) || !read_line(fd,line,sizeof line)) {
        fail("Search server did not reply"); goto bad;
    }
    if(sscanf(line,"FOUND %d",&count)!=1 || count<0 || count>FINDMAX) {
        fail(line); goto bad;
    }
    for(i=0;i<count;i++) {
        if(!read_line(fd,line,sizeof line)) { fail("Incomplete search reply"); goto bad; }
        used=0;
        if(sscanf(line,"%lf\t%lf\t%lf%n",&results[i].lat,&results[i].lon,&results[i].span,&used)!=3 ||
           !used || line[used]!='\t' ||
           !(results[i].lat>=-MAXLAT && results[i].lat<=MAXLAT &&
             results[i].lon>=-180 && results[i].lon<=180 &&
             results[i].span>=10 && results[i].span<=10000000)) {
            fail("Invalid search result"); goto bad;
        }
        name=line+used+1;
        tab=strchr(name,'\t');
        if(tab) *tab=0;
        snprintf(results[i].name,sizeof results[i].name,"%.*s",(int)sizeof(results[i].name)-1,name);
    }
    close_server(fd);
    result_count=count;
    return 1;
bad:
    close_server(fd);
    return 0;
}

static int reverse_place(double a,double b,char *address,size_t size)
{
    int fd;
    char command[128],line[512];
    fd=connect_server(20);
    if(fd<0) return 0;
    snprintf(command,sizeof command,"REVERSE %.8f %.8f\n",a,b);
    if(!send_all(fd,command,strlen(command)) || !read_line(fd,line,sizeof line)) {
        fail("Reverse lookup did not reply"); close_server(fd); return 0;
    }
    close_server(fd);
    if(strncmp(line,"ADDRESS ",8)) { fail(line); return 0; }
    snprintf(address,size,"%.*s",(int)size-1,line[8]?line+8:"No address found");
    return 1;
}

#define AIRMAX 512
#define AIR_UNKNOWN_ALT (-99999)
#define AIR_PREDICT_LIMIT 60
#define AIR_BOUND 1000000000L
struct aircraft {
    long x,y,vx,vy; /* reported pixels, velocity in millipixels/sec */
    int track,alt,speed,ground,pos_age;
    char label[9];
};
struct air_reply {
    int count,age;
    char status[96];
    struct aircraft planes[AIRMAX];
};
static int get_aircraft(double a,double b,double span_m,int w,int h,struct air_reply *r)
{
    int fd,i;
    char cmd[160],line[256];
    r->count=0; r->age=-1; r->status[0]=0;
    fd=connect_server(10);
    if(fd<0) return 0;
    snprintf(cmd,sizeof cmd,"AIR2 %.8f %.8f %.2f %d %d\n",a,b,span_m,w,h);
    if(!send_all(fd,cmd,strlen(cmd)) || !read_line(fd,line,sizeof line)) {
        fail("Aircraft server did not reply"); goto bad;
    }
    if(sscanf(line,"AIR2 %d %d %95[^\n]",&r->count,&r->age,r->status)!=3 ||
       r->count<0 || r->count>AIRMAX || r->age< -1 || r->age>86400 ||
       (r->age<0 && r->count)) {
        fail(line); goto bad;
    }
    for(i=0;i<r->count;i++) {
        struct aircraft *p=&r->planes[i];
        int used=0;
        if(!read_line(fd,line,sizeof line) ||
           sscanf(line,"%ld %ld %d %d %d %d %d %ld %ld %8s%n",&p->x,&p->y,&p->track,&p->alt,
               &p->speed,&p->ground,&p->pos_age,&p->vx,&p->vy,p->label,&used)!=10 || line[used] ||
           p->x< -AIR_BOUND || p->x>AIR_BOUND || p->y< -AIR_BOUND || p->y>AIR_BOUND ||
           p->vx< -AIR_BOUND || p->vx>AIR_BOUND || p->vy< -AIR_BOUND || p->vy>AIR_BOUND ||
           p->pos_age<0 || p->pos_age>60 ||
           p->track< -1 || p->track>=360 || p->speed< -1 || p->speed>3000 ||
           (p->alt!=AIR_UNKNOWN_ALT && (p->alt< -10000 || p->alt>100000)) ||
           (p->ground!=0 && p->ground!=1)) {
            fail("Invalid aircraft record"); goto bad;
        }
    }
    close_server(fd); return 1;
bad:
    r->count=0; r->age=-1;
    close_server(fd); return 0;
}

/* Return 0 offscreen, 1 reported, 2 estimated, 3 stale/capped.
 * Always start at the reported position, not the last drawn frame. */
static int aircraft_position(const struct aircraft *p,int age,int predict,int w,int h,int *x,int *y)
{
    double px=(double)p->x,py=(double)p->y;
    int dt,mode=1;
    if(age<0) return 0;
    age+=p->pos_age;
    if(predict && !p->ground && p->track>=0 && p->speed>0 && (p->vx || p->vy)) {
        dt=age>AIR_PREDICT_LIMIT?AIR_PREDICT_LIMIT:age;
        px+=(double)p->vx*dt/1000.0;
        py+=(double)p->vy*dt/1000.0;
        if(dt>0) mode=2;
    }
    if(age>AIR_PREDICT_LIMIT) mode=3;
    /* Check before narrowing (velocity * 60 can exceed a 32-bit long). */
    if(!(px>=-0.5 && px<w-0.5 && py>=-0.5 && py<h-0.5)) return 0;
    *x=(int)(px+0.5); *y=(int)(py+0.5);
    return mode;
}

static int air_position_selftest(void)
{
    struct aircraft p;
    int x,y;
    memset(&p,0,sizeof p);
    p.x=100; p.y=200; p.track=45; p.speed=100;
    p.vx=2000; p.vy=-1000; p.pos_age=3;
    if(aircraft_position(&p,7,1,800,600,&x,&y)!=2 || x!=120 || y!=190) return 1;
    if(aircraft_position(&p,100,1,800,600,&x,&y)!=3 || x!=220 || y!=140) return 1;
    if(aircraft_position(&p,7,0,800,600,&x,&y)!=1 || x!=100 || y!=200) return 1;
    p.ground=1;
    if(aircraft_position(&p,7,1,800,600,&x,&y)!=1 || x!=100 || y!=200) return 1;
    p.ground=0; p.track=-1;
    if(aircraft_position(&p,7,1,800,600,&x,&y)!=1 || x!=100 || y!=200) return 1;
    p.track=90; p.x=-10; p.y=100; p.vy=0; p.pos_age=0;
    if(aircraft_position(&p,0,1,800,600,&x,&y)!=0) return 1;
    if(aircraft_position(&p,10,1,800,600,&x,&y)!=2 || x!=10 || y!=100) return 1;
    p.vx=AIR_BOUND;
    if(aircraft_position(&p,60,1,800,600,&x,&y)!=0) return 1;
    puts("Aircraft prediction, age, bounds and stale cap passed");
    return 0;
}

struct route_reply { long id, metres, seconds, lat, lon, span; };
/* C89-compatible rounding: old libc math headers may not declare round().
 * Call only after range validation; microdegrees fit in a 32-bit long. */
static long microdegrees(double degrees,long limit)
{
    double scaled=degrees*1000000.0;
    long n=(long)(scaled<0.0?scaled-0.5:scaled+0.5);
    if(n>limit) return limit;
    if(n<-limit) return -limit;
    return n;
}
static int plan_route(int shortest,double a,double b,double c,double d,struct route_reply *r)
{
    int fd;
    char cmd[160],line[256];
    /* Check doubles before casting (including NaN/Inf). The server's latitude
     * bound in integer microdegrees is fractionally smaller than MAXLAT. */
    if(!(a>=-MAXLAT && a<=MAXLAT && c>=-MAXLAT && c<=MAXLAT &&
         b>=-180.0 && b<=180.0 && d>=-180.0 && d<=180.0)) {
        fprintf(stderr,"Invalid local route coordinates: %.8f %.8f to %.8f %.8f\n",a,b,c,d);
        fail("Invalid local route coordinates"); return 0;
    }
    snprintf(cmd,sizeof cmd,"ROUTE %s %ld %ld %ld %ld\n",shortest?"shortest":"fastest",
        microdegrees(a,85051128L),microdegrees(b,180000000L),
        microdegrees(c,85051128L),microdegrees(d,180000000L));
    fprintf(stderr,"Route request: %s",cmd);
    fflush(stderr);
    fd=connect_server(60);
    if(fd<0) return 0;
    if(!send_all(fd,cmd,strlen(cmd)) || !read_line(fd,line,sizeof line)) {
        fail("Route calculation did not reply"); close_server(fd); return 0;
    }
    close_server(fd);
    if(sscanf(line,"ROUTED %ld %ld %ld %ld %ld %ld",&r->id,&r->metres,&r->seconds,&r->lat,&r->lon,&r->span)!=6 ||
       r->id<=0 || r->metres<0 || r->seconds<0 || r->lat < -85051128L || r->lat>85051128L ||
       r->lon < -180000000L || r->lon>180000000L || r->span<10 || r->span>10000000) {
        fail(line); return 0;
    }
    return 1;
}

#define MAXSTEPS 256
struct instruction { long metres,seconds; char text[161]; };
static int get_directions(long id,struct instruction *steps,int *count)
{
    int fd=connect_server(20),n,i;
    char cmd[64],line[256];
    if(fd<0) return 0;
    snprintf(cmd,sizeof cmd,"DIRECTIONS %ld\n",id);
    if(!send_all(fd,cmd,strlen(cmd)) || !read_line(fd,line,sizeof line)) {
        fail("No directions reply"); goto error;
    }
    if(sscanf(line,"STEPS %d",&n)!=1 || n<1) { fail(line); goto error; }
    *count=n>MAXSTEPS?MAXSTEPS:n;
    for(i=0;i<*count;i++) {
        if(!read_line(fd,line,sizeof line) ||
           sscanf(line,"%ld %ld %160[^\n]",&steps[i].metres,&steps[i].seconds,steps[i].text)!=3) {
            fail("Invalid directions reply"); goto error;
        }
    }
    if(n>MAXSTEPS) {
        steps[MAXSTEPS-1].metres=steps[MAXSTEPS-1].seconds=0;
        strcpy(steps[MAXSTEPS-1].text,"Remaining instructions omitted; route too long");
    }
    close_server(fd); return 1;
error:
    close_server(fd); return 0;
}

struct turn_reply { int index,count; long lat,lon,metres,seconds; char text[81]; };
static int get_turn(long id,int index,struct turn_reply *t)
{
    int fd=connect_server(20);
    char cmd[64],line[256],extra;
    if(fd<0) return 0;
    snprintf(cmd,sizeof cmd,"TURN %ld %d\n",id,index);
    if(!send_all(fd,cmd,strlen(cmd)) || !read_line(fd,line,sizeof line)) {
        fail("No turn reply"); goto bad;
    }
    if(sscanf(line,"TURN %d %d %ld %ld %ld %ld %c",&t->index,&t->count,
              &t->lat,&t->lon,&t->metres,&t->seconds,&extra)!=6) {
        fail(line); goto bad;
    }
    if(t->index!=index || t->index<0 || t->index>=t->count ||
       t->lat < -85051128L || t->lat>85051128L || t->lon < -180000000L ||
       t->lon>180000000L || t->metres<0 || t->seconds<0 ||
       !read_line(fd,line,sizeof line) || !line[0] || strlen(line)>80) {
        fail("Invalid turn reply"); goto bad;
    }
    strcpy(t->text,line);
    close_server(fd); return 1;
bad:
    close_server(fd); return 0;
}

/* Read errors are reported before closing the socket can overwrite errno. */
static void map_read_error(const char *what)
{
    int e=errno;
    if(e==EAGAIN || e==EWOULDBLOCK || e==ETIMEDOUT)
        snprintf(error_text,sizeof error_text,"Map %s timed out after %d s",what,map_timeout);
    else if(!e)
        snprintf(error_text,sizeof error_text,"Server closed connection before complete map %s",what);
    else if(e==EMSGSIZE)
        fail("Map reply header too long");
    else
        snprintf(error_text,sizeof error_text,"Map %s read failed: %.160s",what,strerror(e));
}

static int request(const char *profile)
{
    int fd=-1,version;
    unsigned long amount;
    char command[200],head[256];
    unsigned char *next=NULL;
    free(payload); payload=NULL; payload_len=0;
    fd=connect_server(map_timeout);
    if(fd<0) return 0;
    if(route_id) snprintf(command,sizeof command,"MAP %.8f %.8f %.2f %d %d %s %ld\n",lat,lon,span,width,height,profile,route_id);
    else snprintf(command,sizeof command,"MAP %.8f %.8f %.2f %d %d %s\n",lat,lon,span,width,height,profile);
    if(!send_all(fd,command,strlen(command))) { fail("Send failed"); goto bad; }
    if(!read_line(fd,head,sizeof head)) { map_read_error("reply"); goto bad; }
    if(sscanf(head,"OK %d %lu",&version,&amount)!=2 || (version<1 || version>5)) {
        if ((!strcmp(profile,"X11A") || !strcmp(profile,"X11AL")) && !strncmp(head,"ERR expected MAP",16)) {
            close_server(fd);
            return request(!strcmp(profile,"X11A")?"X11F":"X11FL");
        }
        fail(head); goto bad;
    }
    if(amount<1 || amount>MAPMAX) { fail("Map reply exceeds valid payload size"); goto bad; }
    next=(unsigned char *)malloc((size_t)amount);
    if(!next) { fail("Not enough memory for map reply"); goto bad; }
    if(!read_all(fd,next,(size_t)amount)) { map_read_error("data"); goto bad; }
    payload_version=version;
    if(!decode(next,(size_t)amount,0)) { fail("Invalid display list"); goto bad; }
    close_server(fd);
    payload=next; payload_len=(size_t)amount;
    return 1;
bad:
    if(fd>=0) close_server(fd);
    free(next);
    return 0;
}

/* Optional independent elevation raster. It never changes the MAP
 * display-list protocol, and a missing DEM leaves the normal map usable. */
static int request_elevation(void)
{
    int fd,nx,ny,base,step,bands,flag,i,n,valid=0,levels=1;
    char cmd[200],head[256];
    terrain_nx=terrain_ny=terrain_valid=0;
    terrain_error[0]=0;
    fd=connect_server(map_timeout);
    if(fd<0) {
        snprintf(terrain_error,sizeof terrain_error,"%s",error_text);
        return 0;
    }
    snprintf(cmd,sizeof cmd,"%s %.8f %.8f %.2f %d %d\n",hillshade_on?"ELEV2":"ELEV",lat,lon,span,width,height);
    if(!send_all(fd,cmd,strlen(cmd))||!read_line(fd,head,sizeof head)) {
        snprintf(terrain_error,sizeof terrain_error,"No elevation response");goto bad;
    }
    if(hillshade_on ?
       sscanf(head,"ELEV2 %d %d %d %d %d %d %d",&nx,&ny,&base,&step,&bands,&flag,&levels)!=7 :
       sscanf(head,"ELEV1 %d %d %d %d %d %d",&nx,&ny,&base,&step,&bands,&flag)!=6) {
        snprintf(terrain_error,sizeof terrain_error,"%.240s",head);goto bad;
    }
    if(nx<1||nx>ELEVGRID||ny<1||ny>ELEVGRID||base< -17000||base>12000||
        step<1||step>5000||bands<1||bands>ELEVBANDS||levels!=(hillshade_on?ELEVSHADES:1)||(flag!=1&&flag!=2)) {
        snprintf(terrain_error,sizeof terrain_error,"Invalid elevation header");goto bad;
    }
    n=nx*ny;
    if(!read_all(fd,terrain_grid,(size_t)n)) {
        snprintf(terrain_error,sizeof terrain_error,"Incomplete elevation raster");goto bad;
    }
    for(i=0;i<n;i++) {
        if(terrain_grid[i]==255)continue;
        if(terrain_grid[i]>=bands*levels) {
            snprintf(terrain_error,sizeof terrain_error,"Invalid elevation colour index");goto bad;
        }
        valid++;
    }
    if(!valid) { snprintf(terrain_error,sizeof terrain_error,"No elevation coverage");goto bad; }
    terrain_nx=nx;terrain_ny=ny;terrain_base=base;terrain_step=step;
    terrain_bands=bands;terrain_flag=flag;terrain_valid=valid;terrain_levels=levels;
    close_server(fd);
    return 1;
bad:
    close_server(fd);return 0;
}

#ifndef HEADLESS
static Display *dpy;
static Window win;
static GC gc,render_gc;
static Pixmap backing,render_target;
static struct view ui,displayed,air_view;
static struct air_reply air_display;
static time_t air_due,air_received,air_draw_due;
static int active_job;
static unsigned long air_color,air_estimate_color,air_stale_color;
static int same_map(const struct view *a,const struct view *b);
static struct result ui_results[FINDMAX];
static int ui_count;
static char ui_notice[256],route_notice[160];
static int origin_set,dest_set;
static double dest_lat,dest_lon;
static char dest_notice[256];
static char guidance_notice[160];
static int step_count,step_index,step_requested;
static double origin_lat,origin_lon;
struct completion {
    struct job job;
    Pixmap pixmap;
    int count,ok;
    struct route_reply route,other;
    struct turn_reply turn;
    struct air_reply aircraft;
    struct result results[FINDMAX];
    char message[256];
};
static struct completion done;
static int has_done;
static XFontStruct *font,*mapfont;
static unsigned long palette[15],background,ink,statusbg,white;
static unsigned long terrain_palette[ELEVTINTS];
static Atom wmdelete;
static int search_mode,selected,marker_on;
static double marker_lat,marker_lon;
static unsigned long marker_color;
static char query[QUERYMAX+1],search_message[256];
static const char *colors[]={"#fbf8ed","#83a965","#6aadd5","#9a967f","#7a7470","#bcb4a4","#cba24e","#d58a45","#bc6446","#c8c1b4","#d6cfc2","#7137c9","#50545c","#86817b","#a5a4a0"};
static int widths[]={0,1,2,1,1,2,3,4,5,1,1,7,7,3,1};

static unsigned long color(const char *name,unsigned long fallback)
{
    XColor a,b;
    if(XAllocNamedColor(dpy,DefaultColormap(dpy,DefaultScreen(dpy)),name,&a,&b)) return a.pixel;
    return fallback;
}
static int tint_index(int band)
{
    if(terrain_bands<=1)return 0;
    return (band*(ELEVBANDS-1)+(terrain_bands-1)/2)/(terrain_bands-1);
}
/* Coalesce horizontal runs and batch same-colour rectangles. On an 8-bit
 * 486 X server this avoids XImage uploads and thousands of GC switches. */
static void draw_elevation(void)
{
    XRectangle rect[ELEVTINTS][ELEVBATCH];
    int counts[ELEVTINTS]={0};
    int i,j,k,end,x0,x1,y0,y1,b;
    XRectangle *r;
    if(!terrain_nx||!terrain_ny)return;
    for(j=0;j<terrain_ny;j++) {
        if((j&15)==0&&cancelled())return;
        y0=j*height/terrain_ny;y1=(j+1)*height/terrain_ny;
        for(i=0;i<terrain_nx;i=end) {
            b=terrain_grid[j*terrain_nx+i];end=i+1;
            while(end<terrain_nx&&terrain_grid[j*terrain_nx+end]==b)end++;
            if(b==255)continue;
            x0=i*width/terrain_nx;x1=end*width/terrain_nx;
            if(x1<=x0||y1<=y0)continue;
            k=tint_index(b/terrain_levels)*ELEVSHADES+(terrain_levels==1?ELEVNEUTRAL:b%terrain_levels);r=&rect[k][counts[k]++];
            r->x=(short)x0;r->y=(short)y0;
            r->width=(unsigned short)(x1-x0);r->height=(unsigned short)(y1-y0);
            if(counts[k]==ELEVBATCH) {
                XSetForeground(dpy,render_gc,terrain_palette[k]);
                XFillRectangles(dpy,render_target,render_gc,rect[k],counts[k]);
                counts[k]=0;
            }
        }
    }
    for(k=0;k<ELEVTINTS;k++) if(counts[k]) {
        XSetForeground(dpy,render_gc,terrain_palette[k]);
        XFillRectangles(dpy,render_target,render_gc,rect[k],counts[k]);
    }
}
static void draw_elevation_legend(void)
{
    char text[160];
    int w,x=6,y=height-43,i,a,b,coverage;
    if(width<180||height<60)return;
    w=width-12;if(w>350)w=350;
    XSetForeground(dpy,render_gc,background);
    XFillRectangle(dpy,render_target,render_gc,x,y,(unsigned int)w,37);
    XSetForeground(dpy,render_gc,ink);
    XDrawRectangle(dpy,render_target,render_gc,x,y,(unsigned int)w-1,36);
    if(font)XSetFont(dpy,render_gc,font->fid);
    if(!terrain_nx) {
        XDrawString(dpy,render_target,render_gc,x+5,y+13,"Elevation unavailable",21);
        snprintf(text,sizeof text,"%.145s",terrain_error);
        i=(w-10)/(font&&font->max_bounds.width>0?font->max_bounds.width:6);
        if(i>(int)strlen(text))i=(int)strlen(text);
        XDrawString(dpy,render_target,render_gc,x+5,y+28,text,i);
        return;
    }
    coverage=100*terrain_valid/(terrain_nx*terrain_ny);
    snprintf(text,sizeof text,"%s%s %d..%d m | %dm bands | %d%%",
             terrain_flag==2?"DEMO":"DEM",terrain_levels>1?"+shade":"",terrain_base,terrain_base+terrain_step*terrain_bands,terrain_step,coverage);
    i=(w-10)/(font&&font->max_bounds.width>0?font->max_bounds.width:6);
    if(i>(int)strlen(text))i=(int)strlen(text);
    XDrawString(dpy,render_target,render_gc,x+5,y+13,text,i);
    for(i=0;i<terrain_bands;i++){
        a=x+5+i*(w-10)/terrain_bands;b=x+5+(i+1)*(w-10)/terrain_bands;
        XSetForeground(dpy,render_gc,terrain_palette[tint_index(i)*ELEVSHADES+ELEVNEUTRAL]);
        XFillRectangle(dpy,render_target,render_gc,a,y+20,(unsigned int)(b-a),11);
    }
}
static void draw_line(int style,const unsigned char *p,int n)
{
    XPoint points[255];
    int i,ls,lw;
    for(i=0;i<n;i++) {
        points[i].x=(short)u16(p+i*4);
        points[i].y=(short)u16(p+i*4+2);
    }
    ls=(style==3 || style==4)?LineOnOffDash:LineSolid;
    XSetForeground(dpy,render_gc,palette[style]);
    lw=widths[style];
    if(style==12||style==13) {
        lw=(int)((style==12?45.0:18.0)*width/span+0.5);
        if(lw<1)lw=1;
        if(lw>32)lw=32;
    }
    XSetLineAttributes(dpy,render_gc,lw,ls,CapRound,JoinRound);
    XDrawLines(dpy,render_target,render_gc,points,n,CoordModeOrigin);
}
static const unsigned char *label_case(const unsigned char *p,int n,unsigned char *tmp)
{
    int i;
    if(!uppercase_labels) return p;
    for(i=0;i<n;i++) tmp[i]=(p[i]>='a' && p[i]<='z')?(unsigned char)(p[i]-'a'+'A'):p[i];
    return tmp;
}
static void draw_text(int x,int y,const unsigned char *p,int n)
{
    unsigned char upper[256];
    p=label_case(p,n,upper);
    XSetForeground(dpy,render_gc,ink);
    XSetBackground(dpy,render_gc,background);
    if(elevation_on&&terrain_nx) XDrawString(dpy,render_target,render_gc,x,y,(const char *)p,n);
    else XDrawImageString(dpy,render_target,render_gc,x,y,(const char *)p,n);
}
/* Draw the X core font into a 1-bit pixmap, retrieve the pixels, rotate
 * in software, and paint only the set pixels through an X clip mask. */
static void draw_rotated_text(int x,int y,int angle,const unsigned char *p,int n)
{
    Pixmap source,mask;
    GC mgc;
    XImage *im;
    XCharStruct ext;
    int dir,asc,desc,sw,sh,left,right,u,v,dw,dh,ox,oy;
    unsigned char *src,*dst,upper[256];
    p=label_case(p,n,upper);
    if(!mapfont) {
        draw_text(x-n*3,y+4,p,n);
        return;
    }
    XTextExtents(mapfont,(const char *)p,n,&dir,&asc,&desc,&ext);
    left=ext.lbearing<0?ext.lbearing:0;
    right=ext.rbearing>ext.width?ext.rbearing:ext.width;
    sw=right-left; sh=asc+desc;
    if(sw<=0 || sh<=0) return;
    /* Horizontal labels do not require a bitmap round trip. */
    if(angle==0) {
        XSetForeground(dpy,render_gc,ink);
        XDrawString(dpy,render_target,render_gc,x-sw/2-left,y-sh/2+asc,(const char *)p,n);
        return;
    }
    source=XCreatePixmap(dpy,win,(unsigned int)sw,(unsigned int)sh,1);
    mgc=XCreateGC(dpy,source,0,NULL);
    XSetForeground(dpy,mgc,0);
    XFillRectangle(dpy,source,mgc,0,0,(unsigned int)sw,(unsigned int)sh);
    XSetForeground(dpy,mgc,1);
    XSetFont(dpy,mgc,mapfont->fid);
    XDrawString(dpy,source,mgc,-left,asc,(const char *)p,n);
    im=XGetImage(dpy,source,0,0,(unsigned int)sw,(unsigned int)sh,1,ZPixmap);
    XFreeGC(dpy,mgc);
    XFreePixmap(dpy,source);
    if(!im) return;
    src=(unsigned char *)malloc((size_t)sw*sh);
    if(!src) { XDestroyImage(im); return; }
    for(v=0;v<sh;v++)
        for(u=0;u<sw;u++) src[v*sw+u]=(unsigned char)(XGetPixel(im,u,v)!=0);
    XDestroyImage(im);
    dst=rotate_mask(src,sw,sh,angle,&dw,&dh);
    free(src);
    if(!dst) return;
    mask=XCreateBitmapFromData(dpy,win,(const char *)dst,(unsigned int)dw,(unsigned int)dh);
    free(dst);
    if(!mask) return;
    ox=x-dw/2; oy=y-dh/2;
    XSetClipMask(dpy,render_gc,mask);
    XSetClipOrigin(dpy,render_gc,ox,oy);
    XSetForeground(dpy,render_gc,ink);
    XFillRectangle(dpy,render_target,render_gc,ox,oy,(unsigned int)dw,(unsigned int)dh);
    XSetClipMask(dpy,render_gc,None);
    XSetClipOrigin(dpy,render_gc,0,0);
    XFreePixmap(dpy,mask);
}
/* Small overlay; no toolkit and no requests until Return is pressed. */
static void overlay_text(int x,int y,const char *s)
{
    int cells=(ui.width-x-4)/(font && font->max_bounds.width>0?font->max_bounds.width:6);
    int n=(int)strlen(s);
    if(cells<0) return;
    if(n>cells) n=cells;
    if(n) XDrawString(dpy,win,gc,x,y,s,n);
}
static void search_overlay(void)
{
    char line[512];
    int i,boxh=68+(search_mode==2?ui_count*20:0),shortlen;
    if(!search_mode) return;
    if(boxh>ui.height+FOOTER) boxh=ui.height+FOOTER;
    XSetForeground(dpy,gc,statusbg);
    XFillRectangle(dpy,win,gc,0,0,(unsigned int)ui.width,(unsigned int)boxh);
    XSetForeground(dpy,gc,white);
    overlay_text(8,14,"Online place/address search (Nominatim; no private information)");
    shortlen=(ui.width-24)/(font && font->max_bounds.width>0?font->max_bounds.width:6);
    if(shortlen<1) shortlen=1;
    snprintf(line,sizeof line,"> %s%s",strlen(query)>(size_t)shortlen?query+strlen(query)-shortlen:query,
        search_mode==1?"_":"");
    overlay_text(8,32,line);
    if(search_mode==3) overlay_text(8,51,"Searching... waiting for server");
    else if(search_mode==1) overlay_text(8,51,search_message[0]?search_message:"Enter: search   Esc: cancel");
    else {
        overlay_text(8,51,"Up/Down + Enter or 1-5: go   Esc: cancel");
        for(i=0;i<ui_count;i++) {
            if(55+i*20+19>boxh) break;
            XSetForeground(dpy,gc,i==selected?background:statusbg);
            XFillRectangle(dpy,win,gc,4,55+i*20,(unsigned int)(ui.width>8?ui.width-8:1),19);
            XSetForeground(dpy,gc,i==selected?ink:white);
            snprintf(line,sizeof line,"%d. %s",i+1,ui_results[i].name);
            overlay_text(8,69+i*20,line);
        }
    }
    XFlush(dpy);
}
static void draw_marker(void)
{
    double scale,x,y,dx,dy;
    int px,py;
    if(!marker_on) return;
    scale=span/cos(lat*PI/180.0);
    dx=EARTH*(marker_lon-lon)*PI/180.0;
    dy=EARTH*(log(tan(PI/4.0+marker_lat*PI/360.0))-log(tan(PI/4.0+lat*PI/360.0)));
    x=width/2.0+dx*width/scale;
    y=height/2.0-dy*width/scale;
    if(x<8 || y<8 || x>=width-8 || y>=height-8) return;
    px=(int)(x+.5); py=(int)(y+.5);
    XSetLineAttributes(dpy,render_gc,2,LineSolid,CapButt,JoinMiter);
    XSetForeground(dpy,render_gc,marker_color);
    XDrawArc(dpy,render_target,render_gc,px-7,py-7,14,14,0,360*64);
    XDrawLine(dpy,render_target,render_gc,px-10,py,px+10,py);
    XDrawLine(dpy,render_target,render_gc,px,py-10,px,py+10);
}
/* The event thread draws aircraft over the immutable road backing pixmap.
 * A refresh copies that pixmap and draws only the small aircraft overlay. */
static void draw_aircraft(void)
{
    int i,j,n=0,w,h,x,y,tw,th,ascent,cw,collision,age;
    int boxes[AIRMAX][4],px[AIRMAX],py[AIRMAX],mode[AIRMAX],visible_count=0;
    double theta,dx,dy;
    XRectangle clip;
    struct aircraft *p;
    char label[48],alt[16],speed[16],status[128];
    if(!aircraft_on || !backing) return;
    w=displayed.width<ui.width?displayed.width:ui.width;
    h=displayed.height<ui.height?displayed.height:ui.height;
    if(w<1 || h<1) return;
    age=air_display.age;
    if(age>=0) {
        double elapsed=difftime(time(NULL),air_received);
        if(elapsed>0 && elapsed<86400) age+=(int)elapsed;
    }
    if(same_map(&air_view,&displayed) && age>=0 && age<900) {
        clip.x=0; clip.y=0; clip.width=(unsigned short)w; clip.height=(unsigned short)h;
        XSetClipRectangles(dpy,gc,0,0,&clip,1,Unsorted);
        XSetForeground(dpy,gc,air_color);
        XSetBackground(dpy,gc,background);
        XSetLineAttributes(dpy,gc,2,LineSolid,CapButt,JoinMiter);
        for(i=0;i<air_display.count;i++) {
            p=&air_display.planes[i];
            mode[i]=aircraft_position(p,age,air_predict,w,h,&px[i],&py[i]);
            if(!mode[i]) continue;
            visible_count++;
            x=px[i]; y=py[i];
            XSetForeground(dpy,gc,mode[i]==3?air_stale_color:mode[i]==2?air_estimate_color:air_color);
            if(p->ground || p->track<0) {
                XDrawRectangle(dpy,win,gc,x-3,y-3,6,6);
                continue;
            }
            theta=p->track*PI/180.0; dx=sin(theta); dy=-cos(theta);
            XDrawLine(dpy,win,gc,x-(int)(dx*6),y-(int)(dy*6),
                      x+(int)(dx*12),y+(int)(dy*12));
            XDrawLine(dpy,win,gc,x-(int)(dy*7),y+(int)(dx*7),
                      x+(int)(dy*7),y-(int)(dx*7));
            XDrawLine(dpy,win,gc,x-(int)(dx*5)-(int)(dy*3),y-(int)(dy*5)+(int)(dx*3),
                      x-(int)(dx*5)+(int)(dy*3),y-(int)(dy*5)-(int)(dx*3));
        }
        /* Prefer distinct, non-overlapping labels. All symbols are retained. */
        cw=font && font->max_bounds.width>0?font->max_bounds.width:6;
        ascent=font?font->ascent:10; th=ascent+(font?font->descent:3);
        for(i=0;i<air_display.count;i++) {
            if(!mode[i]) continue;
            p=&air_display.planes[i]; x=px[i]+10; y=py[i]-3;
            if(p->alt==AIR_UNKNOWN_ALT) strcpy(alt,"?");
            else snprintf(alt,sizeof alt,"%dft",p->alt);
            if(p->speed<0) strcpy(speed,"?");
            else snprintf(speed,sizeof speed,"%dkt",p->speed);
            if(p->ground) snprintf(label,sizeof label,"%s%s GND %s",mode[i]==3?"!":"",p->label,speed);
            else snprintf(label,sizeof label,"%s%s %s %s",mode[i]==3?"!":mode[i]==2?"~":"",p->label,alt,speed);
            tw=(int)strlen(label)*cw;
            if(x+tw>=w) x=px[i]-10-tw;
            if(x<0 || y-ascent<0 || x+tw>=w || y+th-ascent>=h) continue;
            collision=0;
            for(j=0;j<n;j++) {
                if(x<boxes[j][2] && x+tw>boxes[j][0] && y-ascent<boxes[j][3] &&
                   y+th-ascent>boxes[j][1]) { collision=1; break; }
            }
            if(!collision) for(j=0;j<air_display.count;j++) {
                if(j!=i && mode[j] && x<px[j]+9 && x+tw>px[j]-9 &&
                   y-ascent<py[j]+9 && y+th-ascent>py[j]-9) {
                    collision=1; break;
                }
            }
            if(collision) continue;
            boxes[n][0]=x; boxes[n][1]=y-ascent; boxes[n][2]=x+tw; boxes[n++][3]=y+th-ascent;
            XSetForeground(dpy,gc,mode[i]==3?air_stale_color:mode[i]==2?air_estimate_color:air_color);
            XDrawImageString(dpy,win,gc,x,y,label,(int)strlen(label));
        }
        XSetClipMask(dpy,gc,None);
        snprintf(status,sizeof status,"OpenSky: %d/%d aircraft | %ds old | %.45s | E:%s F:off",
                 visible_count,air_display.count,age,air_display.status,air_predict?"est":"obs");
    } else {
        snprintf(status,sizeof status,"OpenSky: %.80s | F off",
            age>=900?"Snapshot expired":(air_display.status[0]?air_display.status:"Waiting for aircraft"));
    }
    XSetForeground(dpy,gc,statusbg);
    XFillRectangle(dpy,win,gc,0,ui.height+16,(unsigned int)ui.width,16);
    XSetForeground(dpy,gc,white);
    overlay_text(6,ui.height+29,status);
}

static void expose(void)
{
    int w,h,cells,n;
    char first[256];
    const char *notice=ui_notice[0]?ui_notice:guidance_notice[0]?guidance_notice:route_notice[0]?route_notice:dest_notice[0]?dest_notice:"/: search  O: origin  D/S: route  V: compare  G: directions  F: aircraft  Right click: destination  X: 3D view";
    if(backing) {
        w=displayed.width<ui.width?displayed.width:ui.width;
        h=displayed.height+FOOTER<ui.height+FOOTER?displayed.height+FOOTER:ui.height+FOOTER;
        XCopyArea(dpy,backing,win,gc,0,0,(unsigned int)w,(unsigned int)h,0,0);
    } else XClearWindow(dpy,win);
    draw_aircraft();
    XSetForeground(dpy,gc,statusbg);
    XFillRectangle(dpy,win,gc,0,ui.height+52,(unsigned int)ui.width,32);
    XSetForeground(dpy,gc,white);
    cells=(ui.width-10)/(font && font->max_bounds.width>0?font->max_bounds.width:6);
    if(cells<1) cells=1;
    n=(int)strlen(notice);
    if(n>cells) {
        n=cells;
        while(n>cells/2 && notice[n]!=' ') n--;
        if(n<=cells/2) n=cells;
    }
    memcpy(first,notice,(size_t)n); first[n]=0;
    overlay_text(6,ui.height+64,first);
    if(notice[n]) {
        if(notice[n]==' ') n++;
        overlay_text(6,ui.height+80,notice+n);
    }
    search_overlay();
    XFlush(dpy);
}
static Pixmap render_frame(void)
{
    char status[256],stats[256],legend[256],item[40];
    struct timeval start,finish;
    double ms;
    int i;
    const char *short_names[]={"","park","water","path","rail","local","tert","main","hwy","svc","lot"};
    gettimeofday(&start,NULL);
    render_target=XCreatePixmap(dpy,win,(unsigned int)width,(unsigned int)(height+FOOTER),
        (unsigned int)DefaultDepth(dpy,DefaultScreen(dpy)));
    XSetForeground(dpy,render_gc,background);
    XFillRectangle(dpy,render_target,render_gc,0,0,(unsigned int)width,(unsigned int)height);
    if(payload && elevation_on && terrain_nx)draw_elevation();
    if(mapfont) XSetFont(dpy,render_gc,mapfont->fid);
    if(payload && !decode(payload,payload_len,1)) {
        XFreePixmap(dpy,render_target); return None;
    }
    if(cancelled()) { XFreePixmap(dpy,render_target); return None; }
    draw_marker();
    if(payload&&elevation_on)draw_elevation_legend();
    XSync(dpy,False);
    gettimeofday(&finish,NULL);
    ms=(finish.tv_sec-start.tv_sec)*1000.0+(finish.tv_usec-start.tv_usec)/1000.0;
    if(payload) {
        snprintf(status,sizeof status,"%.5f %.5f | %.2f km | %lu B | (c) OpenStreetMap contributors",
            lat,lon,span/1000.0,(unsigned long)payload_len);
        snprintf(stats,sizeof stats,"%.1f ms | lines %lu/%lu | vertices %lu/%lu | labels %lu/%lu",
            ms,shown_lines,lines,shown_vertices,vertices,shown_labels,labels);
        printf("%s\n",stats); fflush(stdout);
    } else {
        snprintf(status,sizeof status,"%.140s | R to retry",error_text);
        stats[0]=0;
    }
    legend[0]=0;
    for(i=1;i<=10;i++) {
        snprintf(item,sizeof item,"%d:%s%s ",i%10,short_names[i],SHOWN(i)?"+":"-");
        strcat(legend,item);
    }
    strcat(legend,labels_on?"B:labels+ ":"B:labels- ");
    strcat(legend,(visible&0x7000U)?"N:aero+ ":"N:aero- ");
    strcat(legend,elevation_on?"Z:elev+ ":"Z:elev- ");
    strcat(legend,hillshade_on?"Y:shade+":"Y:shade-");
    if(font) XSetFont(dpy,render_gc,font->fid);
    XSetForeground(dpy,render_gc,statusbg);
    XFillRectangle(dpy,render_target,render_gc,0,height,(unsigned int)width,FOOTER);
    XSetForeground(dpy,render_gc,white);
    XDrawString(dpy,render_target,render_gc,6,height+13,status,(int)strlen(status));
    XDrawString(dpy,render_target,render_gc,6,height+29,stats,(int)strlen(stats));
    XDrawString(dpy,render_target,render_gc,6,height+45,legend,(int)strlen(legend));
    XSync(dpy,False);
    return render_target;
}
static void set_render_view(const struct view *v)
{
    lat=v->lat; lon=v->lon; span=v->span; width=v->width; height=v->height;
    profile=v->profile; visible=v->visible; labels_on=v->labels_on; route_id=v->route_id; elevation_on=v->elevation_on; hillshade_on=v->hillshade_on;
    marker_on=v->marker_on; marker_lat=v->marker_lat; marker_lon=v->marker_lon;
}
static int same_map(const struct view *a,const struct view *b)
{
    return a->lat==b->lat && a->lon==b->lon && a->span==b->span &&
      a->route_id==b->route_id && a->width==b->width && a->height==b->height && !strcmp(a->profile,b->profile);
}
static void *worker(void *unused)
{
    struct job j;
    struct completion c;
    struct view cached,elev_cached;
    int cache_valid=0,elev_attempted=0;
    Pixmap stale;
    (void)unused;
    memset(&cached,0,sizeof cached);
    memset(&elev_cached,0,sizeof elev_cached);
    for(;;) {
        pthread_mutex_lock(&work_lock);
        while(!pending && !stopping) pthread_cond_wait(&work_cond,&work_lock);
        if(stopping) { pthread_mutex_unlock(&work_lock); break; }
        j=queued; pending=0; worker_serial=j.serial;
        pthread_mutex_unlock(&work_lock);
        memset(&c,0,sizeof c); c.job=j;
        if(j.kind==JOB_MAP) {
            set_render_view(&j.view);
            if(j.force || !cache_valid || !same_map(&cached,&j.view)) {
                cache_valid=request(j.view.profile);
                if(cache_valid) cached=j.view;
            }
            if(!cancelled()&&cache_valid&&j.view.elevation_on&&
               (j.force||!elev_attempted||!same_map(&elev_cached,&j.view)||elev_cached.hillshade_on!=j.view.hillshade_on)) {
                request_elevation();
                if(!cancelled()) { elev_cached=j.view;elev_attempted=1; }
                else elev_attempted=0;
            }
            if(!cancelled()) c.pixmap=render_frame();
        } else if(j.kind==JOB_FIND) {
            c.ok=find_places(j.query);
            c.count=result_count;
            memcpy(c.results,results,sizeof results);
            if(!c.ok) snprintf(c.message,sizeof c.message,"%s",error_text);
        } else if(j.kind==JOB_ROUTE) {
            c.ok=plan_route(j.force==1,j.at_lat,j.at_lon,j.end_lat,j.end_lon,&c.route);
            if(c.ok && j.force==2) c.ok=plan_route(1,j.at_lat,j.at_lon,j.end_lat,j.end_lon,&c.other);
            if(!c.ok) snprintf(c.message,sizeof c.message,"%s",error_text);
        } else if(j.kind==JOB_AIR) {
            c.ok=get_aircraft(j.view.lat,j.view.lon,j.view.span,j.view.width,j.view.height,&c.aircraft);
            if(!c.ok) snprintf(c.message,sizeof c.message,"%s",error_text);
        } else if(j.kind==JOB_DIRECTIONS) {
            c.ok=get_turn(j.view.route_id,j.force,&c.turn);
            if(!c.ok) snprintf(c.message,sizeof c.message,"%s",error_text);
        } else {
            c.ok=reverse_place(j.at_lat,j.at_lon,c.message,sizeof c.message);
            if(!c.ok) snprintf(c.message,sizeof c.message,"%s",error_text);
        }
        stale=None;
        pthread_mutex_lock(&work_lock);
        if(j.serial==serial && !stopping) {
            if(has_done) stale=done.pixmap;
            done=c; has_done=1;
            c.pixmap=None;
            (void)write(wakepipe[1],"x",1);
        }
        pthread_mutex_unlock(&work_lock);
        if(stale) XFreePixmap(dpy,stale);
        if(c.pixmap) XFreePixmap(dpy,c.pixmap);
    }
    free(payload); payload=NULL;
    return NULL;
}
static void cancel_work(void)
{
    pthread_mutex_lock(&work_lock);
    serial++; pending=0; active_job=0;
    if(worker_fd>=0) shutdown(worker_fd,SHUT_RDWR);
    pthread_mutex_unlock(&work_lock);
}
static void submit(int kind,int force,double a,double b)
{
    pthread_mutex_lock(&work_lock);
    serial++;
    if(worker_fd>=0) shutdown(worker_fd,SHUT_RDWR);
    queued.serial=serial; queued.kind=kind; queued.force=force;
    active_job=kind;
    queued.view=ui; queued.at_lat=a; queued.at_lon=b;
    queued.end_lat=dest_set?dest_lat:ui.lat; queued.end_lon=dest_set?dest_lon:ui.lon;
    memcpy(queued.query,query,sizeof query);
    pending=1;
    pthread_cond_signal(&work_cond);
    pthread_mutex_unlock(&work_lock);
    if(kind==JOB_AIR) return;
    snprintf(ui_notice,sizeof ui_notice,"%s",kind==JOB_MAP?"Rendering map...":kind==JOB_REVERSE?"Looking up address...":kind==JOB_ROUTE?"Calculating route...":kind==JOB_DIRECTIONS?"Loading directions...":"Searching...");
    expose();
}
static void consume(void)
{
    struct completion c;
    char buf[64];
    unsigned long current;
    int ready;
    while(read(wakepipe[0],buf,sizeof buf)>0) {}
    pthread_mutex_lock(&work_lock);
    ready=has_done; current=serial;
    if(ready) { c=done; has_done=0; }
    pthread_mutex_unlock(&work_lock);
    if(!ready) return;
    if(c.job.serial!=current) { if(c.pixmap) XFreePixmap(dpy,c.pixmap); return; }
    active_job=0;
    if(c.job.kind==JOB_AIR) {
        if(aircraft_on && same_map(&displayed,&c.job.view)) {
            air_view=c.job.view;
            air_display=c.aircraft;
            air_received=time(NULL); air_draw_due=air_received+1;
            if(!c.ok) snprintf(air_display.status,sizeof air_display.status,"%.95s",c.message);
            if(!c.ok) air_due=time(NULL)+15;
            expose();
        }
        return;
    }
    ui_notice[0]=0;
    if(c.job.kind==JOB_MAP) {
        if(c.pixmap) {
            if(backing) XFreePixmap(dpy,backing);
            if(!same_map(&displayed,&c.job.view)) {
                air_display.count=0; air_display.age=-1; air_display.status[0]=0; air_due=0;
            }
            backing=c.pixmap; displayed=c.job.view;
        } else snprintf(ui_notice,sizeof ui_notice,"Render failed; R to retry");
    } else if(c.job.kind==JOB_FIND) {
        ui_count=c.count; memcpy(ui_results,c.results,sizeof ui_results);
        if(c.ok && c.count>0) { selected=0; search_mode=2; }
        else { search_mode=1; snprintf(search_message,sizeof search_message,"%s",c.ok?"No matches; edit query or Esc":c.message); }
    } else if(c.job.kind==JOB_ROUTE) {
        if(c.ok) {
            step_count=0; guidance_notice[0]=0; ui.route_id=c.route.id; ui.lat=c.route.lat/1e6; ui.lon=c.route.lon/1e6; ui.span=c.route.span;
            if(ui.width>ui.height*1.6) ui.span*=ui.width/(ui.height*1.6);
            if(ui.span>10000000) ui.span=10000000;
            snprintf(route_notice,sizeof route_notice,"%s route: %.2f km, %.1f min | C: clear",
                     c.job.force==1?"Shortest":"Fastest",c.route.metres/1000.0,c.route.seconds/60.0);
            if(c.job.force==2)
                snprintf(route_notice,sizeof route_notice,"Fast %.2f km / %.1f min | Short %.2f km / %.1f min | D/S choose",
                    c.route.metres/1000.0,c.route.seconds/60.0,c.other.metres/1000.0,c.other.seconds/60.0);
            printf("%s\n",route_notice); fflush(stdout);
            submit(JOB_MAP,0,0,0);
            return;
        }
        snprintf(ui_notice,sizeof ui_notice,"%s",c.message);
    } else if(c.job.kind==JOB_DIRECTIONS) {
        if(c.ok) {
            if(!step_count) ui.span=1500;
            step_count=c.turn.count; step_index=step_requested=c.turn.index;
            ui.lat=c.turn.lat/1e6; ui.lon=c.turn.lon/1e6;
            snprintf(guidance_notice,sizeof guidance_notice,"%d/%d: %s (%ld m) | [ ] steps",
                     step_index+1,step_count,c.turn.text,c.turn.metres);
            printf("%s\n",guidance_notice); fflush(stdout);
            submit(JOB_MAP,0,0,0);
            return;
        } else {
            step_requested=step_index;
            snprintf(ui_notice,sizeof ui_notice,"%s",c.message);
        }
    } else {
        snprintf(dest_notice,sizeof dest_notice,"Destination: %.220s",c.ok?c.message:"selected coordinates (address unavailable)");
        printf("%s\n",dest_notice); fflush(stdout);
        submit(JOB_MAP,0,0,0);
        return;
    }
    expose();
}
static void redraw(void) { submit(JOB_MAP,0,0,0); }
static void refresh(void) { submit(JOB_MAP,0,0,0); }
/* Use the actual displayed viewport, not a newer outstanding render. */
static int pointer_coordinates(int x,int y,double *latitude,double *longitude)
{
    double scale,a,b,merc;
    if(!backing || x<0 || y<0 || x>=displayed.width || y>=displayed.height ||
       x>=ui.width || y>=ui.height) return 0;
    scale=displayed.span/cos(displayed.lat*PI/180.0)/displayed.width;
    b=displayed.lon+(x-displayed.width/2.0)*scale/EARTH*180.0/PI;
    merc=log(tan(PI/4.0+displayed.lat*PI/360.0))+(displayed.height/2.0-y)*scale/EARTH;
    a=(2.0*atan(exp(merc))-PI/2.0)*180.0/PI;
    if(a>MAXLAT) a=MAXLAT;
    if(a<-MAXLAT) a=-MAXLAT;
    while(b>180) b-=360;
    while(b<-180) b+=360;
    *latitude=a; *longitude=b; return 1;
}
/* Start a separate viewer at the displayed location, not a pending map.
 * No shell: host, port and coordinates are separate arguments. RETROVIEW
 * can name a custom executable/wrapper; otherwise try PATH then cwd. */
static void launch_retroview(int x,int y,int chosen)
{
    double a,b;
    const char *program=getenv("RETROVIEW");
    char la[32],lo[32],po[16],*args[9];
    int err,custom=program&&*program,initialised=0;
    pid_t pid;
    posix_spawn_file_actions_t actions;
    if(chosen) {
        if(ui.marker_on) { a=ui.marker_lat;b=ui.marker_lon; }
        else if(backing) { a=displayed.lat;b=displayed.lon; }
        else { a=ui.lat;b=ui.lon; }
    } else if(!pointer_coordinates(x,y,&a,&b)) {
        snprintf(ui_notice,sizeof ui_notice,"Move pointer over map, then press X");
        expose();return;
    }
    if(!custom)program="retroview";
    snprintf(la,sizeof la,"%.8f",a);snprintf(lo,sizeof lo,"%.8f",b);
    snprintf(po,sizeof po,"%d",port);
    args[0]=(char *)program;args[1]="-h";args[2]=(char *)host;
    args[3]="-p";args[4]=po;args[5]="-c";args[6]=la;args[7]=lo;args[8]=NULL;
    err=posix_spawn_file_actions_init(&actions);
    if(!err) {
        initialised=1;
        err=posix_spawn_file_actions_addclose(&actions,ConnectionNumber(dpy));
    }
    if(!err)err=posix_spawn_file_actions_addclose(&actions,wakepipe[0]);
    if(!err)err=posix_spawn_file_actions_addclose(&actions,wakepipe[1]);
    if(!err) {
        pthread_mutex_lock(&launch_lock);
        err=posix_spawnp(&pid,program,&actions,NULL,args,environ);
        if(err==ENOENT&&!custom) {
            args[0]="./retroview";
            err=posix_spawn(&pid,args[0],&actions,NULL,args,environ);
        }
        pthread_mutex_unlock(&launch_lock);
    }
    if(initialised)posix_spawn_file_actions_destroy(&actions);
    if(err)snprintf(ui_notice,sizeof ui_notice,"Cannot start RetroView: %.120s (set RETROVIEW)",strerror(err));
    else snprintf(ui_notice,sizeof ui_notice,"RetroView launched at %.5f %.5f",a,b);
    expose();
}
static int center_pointer(int x,int y)
{
    double a,b;
    if(!pointer_coordinates(x,y,&a,&b)) return 0;
    ui.lat=a; ui.lon=b; ui.span=displayed.span;
    return 1;
}
static void lookup_pointer(int x,int y)
{
    double a,b;
    if(!pointer_coordinates(x,y,&a,&b)) return;
    ui.lat=displayed.lat; ui.lon=displayed.lon; ui.span=displayed.span;
    dest_set=1; dest_lat=ui.marker_lat=a; dest_lon=ui.marker_lon=b; ui.marker_on=1;
    route_notice[0]=0; dest_notice[0]=0;
    submit(JOB_REVERSE,0,a,b);
}
/* Shift the view in projected coordinates; same scale as mapserver.py. */
static void pan(double fx,double fy)
{
    double scale=ui.span/cos(ui.lat*PI/180.0),y;
    y=EARTH*log(tan(PI/4.0+ui.lat*PI/360.0));
    y+=fy*scale*ui.height/ui.width;
    ui.lat=(2.0*atan(exp(y/EARTH))-PI/2.0)*180.0/PI;
    ui.lon+=fx*scale/EARTH*180.0/PI;
    if(ui.lat>MAXLAT) ui.lat=MAXLAT;
    if(ui.lat<-MAXLAT) ui.lat=-MAXLAT;
    while(ui.lon>180.0) ui.lon-=360.0;
    while(ui.lon<-180.0) ui.lon+=360.0;
}
static void zoom(double factor)
{
    ui.span*=factor;
    if(ui.span<10.0) ui.span=10.0;
    if(ui.span>10000000.0) ui.span=10000000.0;
}
static int search_key(XKeyEvent *ev)
{
    KeySym key;
    char chars[32];
    int i,n;
    size_t len;
    n=XLookupString(ev,chars,sizeof chars,&key,NULL);
    if(key==XK_Escape) { cancel_work(); search_mode=0; ui_notice[0]=0; if(!backing || !same_map(&displayed,&ui)) refresh(); else expose(); return 0; }
    if(search_mode==3) return 0;
    if(search_mode==2) {
        if(key==XK_Up && selected>0) selected--;
        else if(key==XK_Down && selected+1<ui_count) selected++;
        else if(key>=XK_1 && key<XK_1+(KeySym)ui_count) {
            selected=(int)(key-XK_1); key=XK_Return;
        }
        if(key==XK_Return || key==XK_KP_Enter) {
            ui.lat=ui.marker_lat=ui_results[selected].lat;
            ui.lon=ui.marker_lon=ui_results[selected].lon;
            ui.span=ui_results[selected].span;
            ui.marker_on=1; search_mode=0;
            dest_set=1; dest_lat=ui.lat; dest_lon=ui.lon;
            dest_notice[0]=0; route_notice[0]=0;
            return 1;
        }
        search_overlay(); return 0;
    }
    if(key==XK_Return || key==XK_KP_Enter) {
        if(!query[0]) return 0;
        search_mode=3; submit(JOB_FIND,0,0,0); return 0;
    }
    len=strlen(query);
    if(key==XK_BackSpace || key==XK_Delete) { if(len) query[len-1]=0; }
    else if((ev->state&ControlMask) && key==XK_u) query[0]=0;
    else for(i=0;i<n && len<QUERYMAX;i++)
        if((unsigned char)chars[i]>=32 && (unsigned char)chars[i]<127) {
            query[len++]=chars[i]; query[len]=0;
        }
    search_message[0]=0; search_overlay(); return 0;
}
static int gui(void)
{
    int i,screen,quit=0,changed,drag=0,sx=0,sy=0;
    XEvent ev,last;
    KeySym key;
    XSizeHints hints;
    pthread_t thread;
    fd_set fds;
    int xfd,fdmax;
    struct timeval poll_wait;
    ui.lat=lat; ui.lon=lon; ui.span=span; ui.width=width; ui.height=height;
    ui.profile=profile; ui.visible=visible; ui.labels_on=labels_on; ui.route_id=route_id; ui.elevation_on=elevation_on; ui.hillshade_on=hillshade_on;
    if(!XInitThreads()) { fprintf(stderr,"Xlib thread support unavailable\n"); return 1; }
    dpy=XOpenDisplay(NULL);
    if(!dpy) { fprintf(stderr,"Cannot open X display\n"); return 1; }
    screen=DefaultScreen(dpy);
    ink=BlackPixel(dpy,screen); white=WhitePixel(dpy,screen);
    background=color(colors[0],white);
    statusbg=color("#343c42",ink);
    marker_color=color("#c02020",ink);
    air_color=color("#164c9a",ink);
    air_estimate_color=color("#087b82",ink);
    air_stale_color=color("#777777",ink);
    air_display.age=-1;
    for(i=1;i<=14;i++) palette[i]=color(colors[i],ink);
    {
        static const char *tints[ELEVBANDS]={"#c4e1b8","#b3d49f","#a5c88f","#b7d49a",
            "#d1dea6","#e0e3af","#eee1ad","#ead2a2","#e4c29b","#d6ad8e","#c79a85","#b98b79"};
        int shade,k;
        unsigned int rgb[3],v[3];
        char name[16];
        /* Allocate neutral colours first, then the 72 variants. If the
         * colormap is full, retain the original elevation tint. */
        for(i=0;i<ELEVBANDS;i++)
            terrain_palette[i*ELEVSHADES+ELEVNEUTRAL]=color(tints[i],background);
        for(i=0;i<ELEVBANDS;i++) {
            sscanf(tints[i],"#%2x%2x%2x",&rgb[0],&rgb[1],&rgb[2]);
            for(shade=0;shade<ELEVSHADES;shade++) {
                if(shade==ELEVNEUTRAL)continue;
                for(k=0;k<3;k++)
                    v[k]=shade<ELEVNEUTRAL?rgb[k]*(100-8*(ELEVNEUTRAL-shade))/100:
                        rgb[k]+(255-rgb[k])*8*(shade-ELEVNEUTRAL)/100;
                snprintf(name,sizeof name,"#%02x%02x%02x",v[0],v[1],v[2]);
                terrain_palette[i*ELEVSHADES+shade]=color(name,terrain_palette[i*ELEVSHADES+ELEVNEUTRAL]);
            }
        }
    }
    win=XCreateSimpleWindow(dpy,RootWindow(dpy,screen),20,20,(unsigned int)ui.width,
        (unsigned int)(ui.height+FOOTER),0,ink,background);
    XStoreName(dpy,win,"RetroMap 0.19.2");
    memset(&hints,0,sizeof hints);
    hints.flags=PMinSize|PMaxSize; hints.min_width=160; hints.min_height=120;
    hints.max_width=4096; hints.max_height=4096+FOOTER;
    XSetWMNormalHints(dpy,win,&hints);
    wmdelete=XInternAtom(dpy,"WM_DELETE_WINDOW",False);
    XSetWMProtocols(dpy,win,&wmdelete,1);
    gc=XCreateGC(dpy,win,0,NULL);
    font=XLoadQueryFont(dpy,"fixed");
    mapfont=XLoadQueryFont(dpy,"7x13bold");
    if(!mapfont) mapfont=XLoadQueryFont(dpy,"-misc-fixed-bold-r-normal--13-120-75-75-c-70-iso8859-1");
    if(!mapfont) mapfont=font;
    if(font) XSetFont(dpy,gc,font->fid);
    render_gc=XCreateGC(dpy,win,0,NULL);
    if(font) XSetFont(dpy,render_gc,font->fid);
    XSetGraphicsExposures(dpy,gc,False);
    if(pipe(wakepipe)<0) { perror("pipe"); return 1; }
    fcntl(wakepipe[0],F_SETFL,O_NONBLOCK);
    fcntl(wakepipe[1],F_SETFL,O_NONBLOCK);
    if(pthread_create(&thread,NULL,worker,NULL)!=0) { fprintf(stderr,"Cannot start render worker\n"); return 1; }
    xfd=ConnectionNumber(dpy); fdmax=xfd>wakepipe[0]?xfd:wakepipe[0];
    XSelectInput(dpy,win,ExposureMask|KeyPressMask|StructureNotifyMask|ButtonPressMask|ButtonReleaseMask);
    XStoreName(dpy,win,"RetroMap 0.23");
    XMapWindow(dpy,win);
    refresh();
    while(!quit) {
        while(waitpid(-1,NULL,WNOHANG)>0) {}
        if(aircraft_on && backing && !active_job && !search_mode && !drag &&
           same_map(&ui,&displayed) && time(NULL)>=air_due) {
            air_due=time(NULL)+air_poll;
            submit(JOB_AIR,0,0,0);
        }
        if(aircraft_on && backing && air_display.age>=0 && !search_mode && !drag &&
           same_map(&ui,&displayed) && time(NULL)>=air_draw_due) {
            air_draw_due=time(NULL)+1;
            expose();  /* 1 Hz, no map render or network request */
        }
        if(!XPending(dpy)) {
            FD_ZERO(&fds); FD_SET(xfd,&fds); FD_SET(wakepipe[0],&fds);
            poll_wait.tv_sec=0; poll_wait.tv_usec=100000;
            if(select(fdmax+1,&fds,NULL,NULL,&poll_wait)<0) {
                if(errno==EINTR) continue;
                break;
            }
            if(FD_ISSET(wakepipe[0],&fds)) consume();
            if(!XPending(dpy)) continue;
        }
        XNextEvent(dpy,&ev);
        changed=0;
        switch(ev.type) {
        case Expose: if(ev.xexpose.count==0) expose(); break;
        case ConfigureNotify:
            while(XCheckTypedWindowEvent(dpy,win,ConfigureNotify,&last)) ev=last;
            if(ev.xconfigure.width!=ui.width || ev.xconfigure.height!=ui.height+FOOTER) {
                ui.width=ev.xconfigure.width; ui.height=ev.xconfigure.height-FOOTER;
                if(ui.width<16) ui.width=16;
                if(ui.height<16) ui.height=16;
                XClearWindow(dpy,win);
                changed=1;
            }
            break;
        case KeyPress:
            if(search_mode) { changed=search_key(&ev.xkey); break; }
            key=XLookupKeysym(&ev.xkey,0);
            if(key==XK_q || key==XK_Escape) quit=1;
            else if(key==XK_Left || key==XK_h) { pan(-.25,0); changed=1; }
            else if(key==XK_Right || key==XK_l) { pan(.25,0); changed=1; }
            else if(key==XK_Up || key==XK_k) { pan(0,.25); changed=1; }
            else if(key==XK_Down || key==XK_j) { pan(0,-.25); changed=1; }
            else if(key==XK_equal || key==XK_plus || key==XK_KP_Add) { zoom(.5); changed=1; }
            else if(key==XK_minus || key==XK_KP_Subtract) { zoom(2); changed=1; }
            else if(key>=XK_0 && key<=XK_9) {
                i=(int)(key-XK_0); if(i==0) i=10;
                ui.visible^=1U<<i; redraw();
            }
            else if(key==XK_f) {
                aircraft_on=!aircraft_on;
                air_display.count=0; air_display.age=-1; air_display.status[0]=0;
                air_due=0; expose();
            }
            else if(key==XK_e) { air_predict=!air_predict; expose(); }
            else if(key==XK_n) { ui.visible^=0x7000U; redraw(); }
            else if(key==XK_z) { ui.elevation_on=!ui.elevation_on; redraw(); }
            else if(key==XK_y) {
                ui.hillshade_on=!ui.elevation_on||!ui.hillshade_on;
                ui.elevation_on=1; redraw();
            }
            else if(key==XK_b) { ui.labels_on=!ui.labels_on; redraw(); }
            else if(key==XK_a) { ui.visible=ALL_STYLES; ui.labels_on=1; redraw(); }
            else if(key==XK_space) redraw();
            else if(key==XK_t) {
                if(!strcmp(ui.profile,"X11A")) ui.profile="X11AL";
                else if(!strcmp(ui.profile,"X11AL")) ui.profile="X11A";
                else if(!strcmp(ui.profile,"X11F")) ui.profile="X11FL";
                else if(!strcmp(ui.profile,"X11FL")) ui.profile="X11F";
                else ui.profile=!strcmp(ui.profile,"X11R")?"X11":"X11R";
                changed=1;
            }
            else if(key==XK_slash) { cancel_work(); search_mode=1; search_message[0]=0; ui_notice[0]=0; expose(); }
            else if(key==XK_o) {
                cancel_work(); origin_set=1; origin_lat=ui.lat; origin_lon=ui.lon;
                dest_set=0; dest_notice[0]=0;
                snprintf(ui_notice,sizeof ui_notice,"Origin %.5f %.5f. Locate destination, then D fastest / S shortest",origin_lat,origin_lon);
                expose();
            }
            else if(key==XK_d || key==XK_s || key==XK_v) {
                if(origin_set) {
                    if(!dest_set) { dest_set=1; dest_lat=ui.lat; dest_lon=ui.lon; }
                    submit(JOB_ROUTE,key==XK_v?2:key==XK_s,origin_lat,origin_lon);
                }
                else { snprintf(ui_notice,sizeof ui_notice,"Set origin at map centre with O first"); expose(); }
            }
            else if(key==XK_g && ui.route_id) {
                step_count=0; step_index=step_requested=0; guidance_notice[0]=0;
                submit(JOB_DIRECTIONS,0,0,0);
            }
            else if((key==XK_bracketleft || key==XK_bracketright) && step_count) {
                int next=step_requested+(key==XK_bracketleft?-1:1);
                if(next>=0 && next<step_count) {
                    step_requested=next;
                    submit(JOB_DIRECTIONS,next,0,0);
                }
            }
            else if(key==XK_c) { ui.route_id=0; step_count=0; guidance_notice[0]=0; route_notice[0]=0; redraw(); }
            else if(key==XK_m) { ui.marker_on=0; dest_set=0; dest_notice[0]=0; redraw(); }
            else if(key==XK_x) launch_retroview(ev.xkey.x,ev.xkey.y,(ev.xkey.state&ShiftMask)!=0);
            else if(key==XK_i) lookup_pointer(ev.xkey.x,ev.xkey.y);
            else if(key==XK_p) changed=center_pointer(ev.xkey.x,ev.xkey.y);
            else if(key==XK_r) submit(JOB_MAP,1,0,0);
            break;
        case ButtonPress:
            if(search_mode) break;
            if(ev.xbutton.y>=ui.height) break;
            if(ev.xbutton.button==Button3) lookup_pointer(ev.xbutton.x,ev.xbutton.y);
            else if(ev.xbutton.button==Button2) changed=center_pointer(ev.xbutton.x,ev.xbutton.y);
            else if(ev.xbutton.button==Button4) { zoom(.5); changed=1; }
            else if(ev.xbutton.button==Button5) { zoom(2); changed=1; }
            else if(ev.xbutton.button==Button1) {
                cancel_work();
                if(backing) { ui.lat=displayed.lat; ui.lon=displayed.lon; ui.span=displayed.span; }
                drag=1; sx=ev.xbutton.x; sy=ev.xbutton.y;
            }
            break;
        case ButtonRelease:
            if(search_mode) { drag=0; break; }
            if(drag && ev.xbutton.button==Button1) {
                drag=0;
                if(abs(ev.xbutton.x-sx)+abs(ev.xbutton.y-sy)<5)
                    changed=center_pointer(sx,sy);
                else {
                    pan((sx-ev.xbutton.x)/(double)ui.width,(ev.xbutton.y-sy)/(double)ui.height);
                    changed=1;
                }
            }
            break;
        case ClientMessage: if((Atom)ev.xclient.data.l[0]==wmdelete) quit=1; break;
        }
        if(changed && !quit) { if(search_mode) expose(); else refresh(); }
    }
    cancel_work();
    pthread_mutex_lock(&work_lock); stopping=1; pthread_cond_signal(&work_cond); pthread_mutex_unlock(&work_lock);
    pthread_join(thread,NULL);
    if(has_done && done.pixmap) XFreePixmap(dpy,done.pixmap);
    close(wakepipe[0]); close(wakepipe[1]);
    if(backing) XFreePixmap(dpy,backing);
    XFreeGC(dpy,render_gc);
    if(mapfont && mapfont!=font) XFreeFont(dpy,mapfont);
    if(font) XFreeFont(dpy,font);
    XFreeGC(dpy,gc);
    XCloseDisplay(dpy);
    return 0;
}
#endif

static void usage(const char *name)
{
    fprintf(stderr,"Usage: %s [-h host] [-p port] [-c latitude longitude] [-s metres] [-g width height] [--map-timeout seconds] [--dump] [--elevation] [--hillshade] [--aircraft] [--air-dump] [--air-poll seconds] [--no-air-predict] [--flat] [--no-aeroway] [--uppercase] [--legacy] [--hide 23b] [--hgr] [--selftest] [--find QUERY] [--reverse LAT LON] [--route fastest|shortest LAT1 LON1 LAT2 LON2] [--route-id ID] [--directions ID] [--turn ID INDEX]\n",name);
}
int main(int argc,char **argv)
{
    int i,dump=0,air_dump=0;
    const char *find_query=NULL;
    int reverse_query=0,route_query=0,shortest=0;
    double ends[4]={0,0,0,0};
    struct route_reply rr;
    long directions_id=0,turn_id=0;
    int turn_index=0;
    double revlat=0,revlon=0;
    char address[256];
    signal(SIGPIPE,SIG_IGN);
#ifdef HEADLESS
    dump=1;
#endif
    for(i=1;i<argc;i++) {
        if(!strcmp(argv[i],"-h") && i+1<argc) host=argv[++i];
        else if(!strcmp(argv[i],"-p") && i+1<argc) port=atoi(argv[++i]);
        else if(!strcmp(argv[i],"-c") && i+2<argc) { lat=atof(argv[++i]); lon=atof(argv[++i]); }
        else if(!strcmp(argv[i],"-s") && i+1<argc) span=atof(argv[++i]);
        else if(!strcmp(argv[i],"-g") && i+2<argc) { width=atoi(argv[++i]); height=atoi(argv[++i]); }
        else if(!strcmp(argv[i],"--map-timeout") && i+1<argc) {
            char *end;
            long n=strtol(argv[++i],&end,10);
            if(*end || n<1 || n>3600) { usage(argv[0]); return 1; }
            map_timeout=(int)n;
        }
        else if(!strcmp(argv[i],"--dump")) dump=1;
        else if(!strcmp(argv[i],"--elevation")) elevation_on=1;
        else if(!strcmp(argv[i],"--hillshade")) elevation_on=hillshade_on=1;
        else if(!strcmp(argv[i],"--aircraft")) aircraft_on=1;
        else if(!strcmp(argv[i],"--air-dump")) air_dump=1;
        else if(!strcmp(argv[i],"--air-poll") && i+1<argc) {
            char *end;
            long n=strtol(argv[++i],&end,10);
            if(*end || n<1 || n>3600) { usage(argv[0]); return 1; }
            air_poll=(int)n;
        }
        else if(!strcmp(argv[i],"--no-air-predict")) air_predict=0;
        else if(!strcmp(argv[i],"--uppercase")) uppercase_labels=1;
        else if(!strcmp(argv[i],"--find") && i+1<argc) find_query=argv[++i];
        else if(!strcmp(argv[i],"--reverse") && i+2<argc) { revlat=atof(argv[++i]); revlon=atof(argv[++i]); reverse_query=1; }
        else if(!strcmp(argv[i],"--turn") && i+2<argc) {
            turn_id=atol(argv[++i]); turn_index=atoi(argv[++i]);
            if(turn_id<=0 || turn_index<0) { usage(argv[0]); return 1; }
        }
        else if(!strcmp(argv[i],"--directions") && i+1<argc) directions_id=atol(argv[++i]);
        else if(!strcmp(argv[i],"--route-id") && i+1<argc) route_id=atol(argv[++i]);
        else if(!strcmp(argv[i],"--route") && i+5<argc) {
            const char *mode=argv[++i]; int j;
            if(strcmp(mode,"fastest") && strcmp(mode,"shortest")) { usage(argv[0]); return 1; }
            shortest=!strcmp(mode,"shortest"); route_query=1;
            for(j=0;j<4;j++) ends[j]=atof(argv[++i]);
        }
        else if(!strcmp(argv[i],"--flat")) profile=!strcmp(profile,"X11R")?"X11":!strcmp(profile,"X11A")?"X11AL":"X11FL";
        else if(!strcmp(argv[i],"--no-aeroway")) profile=!strcmp(profile,"X11AL")?"X11FL":!strcmp(profile,"X11A")?"X11F":profile;
        else if(!strcmp(argv[i],"--legacy")) profile=(!strcmp(profile,"X11FL")||!strcmp(profile,"X11AL"))?"X11":"X11R";
        else if(!strcmp(argv[i],"--hide") && i+1<argc) {
            if(!hide_keys(argv[++i])) { usage(argv[0]); return 1; }
        }
        else if(!strcmp(argv[i],"--selftest")) return rotation_selftest() || air_position_selftest();
        else if(!strcmp(argv[i],"--hgr")) { profile="HGR"; width=280; height=192; dump=1; }
        else { usage(argv[0]); return 1; }
    }
    if(!(lat>=-MAXLAT && lat<=MAXLAT && lon>=-180 && lon<=180 && span>=10 && span<=10000000)
        || port<1 || port>65535 || width<16 || width>4096 || height<16 || height>4096) {
        usage(argv[0]); return 1;
    }
    if(air_dump) {
        static struct air_reply air;
        if(!get_aircraft(lat,lon,span,width,height,&air)) { fprintf(stderr,"%s\n",error_text); return 1; }
        printf("AIR2 %d %d %s (OpenSky Network / synthetic demo)\n",air.count,air.age,air.status);
        for(i=0;i<air.count;i++) {
            struct aircraft *p=&air.planes[i];
            printf("%ld %ld %d %d %d %d %d %ld %ld %s\n",p->x,p->y,p->track,p->alt,p->speed,p->ground,p->pos_age,p->vx,p->vy,p->label);
        }
        return 0;
    }
    if(turn_id) {
        struct turn_reply turn;
        if(!get_turn(turn_id,turn_index,&turn)) { fprintf(stderr,"%s\n",error_text); return 1; }
        printf("%d/%d %ld %ld %ld m %ld s %s\n",turn.index+1,turn.count,turn.lat,turn.lon,turn.metres,turn.seconds,turn.text);
        return 0;
    }
    if(directions_id) {
        static struct instruction steps[MAXSTEPS];
        int count;
        if(!get_directions(directions_id,steps,&count)) { fprintf(stderr,"%s\n",error_text); return 1; }
        for(i=0;i<count;i++) printf("%d. %s (%ld m, %ld s)\n",i+1,steps[i].text,steps[i].metres,steps[i].seconds);
        return 0;
    }
    if(route_query) {
        if(!(fabs(ends[0])<=MAXLAT && fabs(ends[2])<=MAXLAT && fabs(ends[1])<=180 && fabs(ends[3])<=180)) { usage(argv[0]); return 1; }
        if(!plan_route(shortest,ends[0],ends[1],ends[2],ends[3],&rr)) { fprintf(stderr,"%s\n",error_text); return 1; }
        printf("ROUTED %ld %ld %ld %ld %ld %ld\n",rr.id,rr.metres,rr.seconds,rr.lat,rr.lon,rr.span);
        return 0;
    }
    if(reverse_query) {
        if(!reverse_place(revlat,revlon,address,sizeof address)) { fprintf(stderr,"%s\n",error_text); return 1; }
        printf("%s (c) OpenStreetMap contributors\n",address); return 0;
    }
    if(find_query) {
        if(!find_places(find_query)) { fprintf(stderr,"%s\n",error_text); return 1; }
        printf("FOUND %d (c) OpenStreetMap contributors\n",result_count);
        for(i=0;i<result_count;i++)
            printf("%d. %.8f %.8f %.0f m %s\n",i+1,results[i].lat,results[i].lon,results[i].span,results[i].name);
        return 0;
    }
    if(dump) {
        if(!request(profile)) { fprintf(stderr,"%s\n",error_text); return 1; }
        printf("%s: %lu bytes, %lu polylines, %lu vertices, %lu labels (%lu angle-coded)\n",
            profile,(unsigned long)payload_len,lines,vertices,labels,rotated);
        printf("Visible: %lu/%lu polylines, %lu/%lu vertices, %lu/%lu labels\n",
            shown_lines,lines,shown_vertices,vertices,shown_labels,labels);
        for(i=1;i<=14;i++) if(class_lines[i])
            printf("  %2d %-9s %s %lu lines, %lu vertices\n",i,class_names[i],SHOWN(i)?"on ":"off",class_lines[i],class_vertices[i]);
        if(elevation_on) {
            if(!request_elevation()) { fprintf(stderr,"Elevation: %s\n",terrain_error);free(payload);return 1; }
            printf("Elevation: %dx%d, %d..%d m, %d m bands, %d/%d cells covered%s\n",
                   terrain_nx,terrain_ny,terrain_base,terrain_base+terrain_step*terrain_bands,
                   terrain_step,terrain_valid,terrain_nx*terrain_ny,terrain_flag==2?" (demo)":"");
            if(terrain_levels>1)printf("Hill shade: %d levels, NW illumination\n",terrain_levels);
        }
        free(payload);
        return 0;
    }
#ifndef HEADLESS
    return gui();
#else
    return 0;
#endif
}
