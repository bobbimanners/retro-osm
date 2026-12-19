/* RetroMap 0.3 - ANSI C / POSIX sockets / Xlib. */
#define _POSIX_C_SOURCE 200112L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <errno.h>
#include <unistd.h>
#include <sys/types.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <netdb.h>
#include <netinet/in.h>
#ifndef HEADLESS
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/keysym.h>
#endif

#define PI 3.14159265358979323846
#define EARTH 6378137.0
#define MAPMAX (4UL*1024*1024)
#define MAXLAT 85.05112878
#define FOOTER 52
#define ALL_STYLES 0x7feU
#define SHOWN(k) (visible & (1U<<(k)))

static const char *host="127.0.0.1";
static int port=8765;
static double lat=43.75,lon=-79.58,span=6000.0;
static int width=800,height=578;
static char error_text[256];
static unsigned char *payload;
static size_t payload_len;
static unsigned long lines,vertices,labels,rotated;
static int payload_version;
static const char *profile="X11F";
static unsigned int visible=ALL_STYLES;
static int labels_on=1;
static unsigned long shown_lines,shown_vertices,shown_labels;
static unsigned long class_lines[11],class_vertices[11];
static const char *class_names[]={"","parks","water","paths","rail","local","tertiary","main","motorway","service","parking"};

static int hide_keys(const char *keys)
{
    for(;*keys;keys++) {
        if(*keys>='1' && *keys<='9') visible &= ~(1U<<(*keys-'0'));
        else if(*keys=='0') visible &= ~(1U<<10);
        else if(*keys=='b' || *keys=='B') labels_on=0;
        else if(*keys!=',') return 0;
    }
    return 1;
}

static void fail(const char *s)
{
    snprintf(error_text,sizeof error_text,"%s",s);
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
        if(k<=0) return 0;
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
    lines=vertices=labels=rotated=0;
    shown_lines=shown_vertices=shown_labels=0;
    memset(class_lines,0,sizeof class_lines);
    memset(class_vertices,0,sizeof class_vertices);
    while(at<size) {
        op=p[at++];
        if(op==0) return at==size;
        if(op==1) {
            if(size-at<2) return 0;
            style=p[at++]; n=p[at++];
            if(style<1 || style>(payload_version>=3?10:8) || n<2 || size-at<(size_t)n*4) return 0;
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

static int request(const char *profile)
{
    int fd=-1,i,version;
    unsigned long amount;
    char command[200],head[256];
    struct hostent *he;
    struct sockaddr_in sa;
    struct timeval timeout;
    unsigned char *next=NULL;
    free(payload); payload=NULL; payload_len=0;
    error_text[0]=0;
    he=gethostbyname(host);
    if(!he || he->h_addrtype!=AF_INET || he->h_length!=4) {
        fail("Cannot resolve server hostname"); return 0;
    }
    memset(&sa,0,sizeof sa); sa.sin_family=AF_INET;
    sa.sin_port=htons((unsigned short)port);
    memcpy(&sa.sin_addr,he->h_addr_list[0],4);
    fd=socket(AF_INET,SOCK_STREAM,0);
    if(fd<0) { fail("Cannot open socket"); goto bad; }
    timeout.tv_sec=10; timeout.tv_usec=0;
    setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&timeout,sizeof timeout);
    setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&timeout,sizeof timeout);
    if(connect(fd,(struct sockaddr *)&sa,sizeof sa)<0) {
        fail("Cannot connect to map server"); goto bad;
    }
    snprintf(command,sizeof command,"MAP %.8f %.8f %.2f %d %d %s\n",lat,lon,span,width,height,profile);
    if(!send_all(fd,command,strlen(command))) { fail("Send failed"); goto bad; }
    for(i=0;i<(int)sizeof(head)-1;i++) {
        if(!read_all(fd,head+i,1)) { fail("Incomplete reply"); goto bad; }
        if(head[i]=='\n') break;
    }
    head[i]=0;
    if(sscanf(head,"OK %d %lu",&version,&amount)!=2 || (version<1 || version>3) || amount<1 || amount>MAPMAX) {
        fail(head); goto bad;
    }
    next=(unsigned char *)malloc((size_t)amount);
    if(!next || !read_all(fd,next,(size_t)amount)) { fail("Incomplete map data"); goto bad; }
    payload_version=version;
    if(!decode(next,(size_t)amount,0)) { fail("Invalid display list"); goto bad; }
    close(fd);
    payload=next; payload_len=(size_t)amount;
    return 1;
bad:
    if(fd>=0) close(fd);
    free(next);
    return 0;
}

#ifndef HEADLESS
static Display *dpy;
static Window win;
static GC gc;
static Pixmap backing;
static XFontStruct *font;
static unsigned long palette[11],background,ink,statusbg,white;
static Atom wmdelete;
static const char *colors[]={"#fbf8ed","#83a965","#6aadd5","#9a967f","#7a7470","#bcb4a4","#cba24e","#d58a45","#bc6446","#c8c1b4","#d6cfc2"};
static int widths[]={0,1,2,1,1,2,3,4,5,1,1};

static unsigned long color(const char *name,unsigned long fallback)
{
    XColor a,b;
    if(XAllocNamedColor(dpy,DefaultColormap(dpy,DefaultScreen(dpy)),name,&a,&b)) return a.pixel;
    return fallback;
}
static void draw_line(int style,const unsigned char *p,int n)
{
    XPoint points[255];
    int i,ls;
    for(i=0;i<n;i++) {
        points[i].x=(short)u16(p+i*4);
        points[i].y=(short)u16(p+i*4+2);
    }
    ls=(style==3 || style==4)?LineOnOffDash:LineSolid;
    XSetForeground(dpy,gc,palette[style]);
    XSetLineAttributes(dpy,gc,widths[style],ls,CapRound,JoinRound);
    XDrawLines(dpy,backing,gc,points,n,CoordModeOrigin);
}
static void draw_text(int x,int y,const unsigned char *p,int n)
{
    XSetForeground(dpy,gc,ink);
    XSetBackground(dpy,gc,background);
    XDrawImageString(dpy,backing,gc,x,y,(const char *)p,n);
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
    unsigned char *src,*dst;
    if(!font) {
        draw_text(x-n*3,y+4,p,n);
        return;
    }
    XTextExtents(font,(const char *)p,n,&dir,&asc,&desc,&ext);
    left=ext.lbearing<0?ext.lbearing:0;
    right=ext.rbearing>ext.width?ext.rbearing:ext.width;
    sw=right-left; sh=asc+desc;
    if(sw<=0 || sh<=0) return;
    /* Horizontal labels do not require a bitmap round trip. */
    if(angle==0) {
        XSetForeground(dpy,gc,ink);
        XDrawString(dpy,backing,gc,x-sw/2-left,y-sh/2+asc,(const char *)p,n);
        return;
    }
    source=XCreatePixmap(dpy,win,(unsigned int)sw,(unsigned int)sh,1);
    mgc=XCreateGC(dpy,source,0,NULL);
    XSetForeground(dpy,mgc,0);
    XFillRectangle(dpy,source,mgc,0,0,(unsigned int)sw,(unsigned int)sh);
    XSetForeground(dpy,mgc,1);
    XSetFont(dpy,mgc,font->fid);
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
    XSetClipMask(dpy,gc,mask);
    XSetClipOrigin(dpy,gc,ox,oy);
    XSetForeground(dpy,gc,ink);
    XFillRectangle(dpy,backing,gc,ox,oy,(unsigned int)dw,(unsigned int)dh);
    XSetClipMask(dpy,gc,None);
    XSetClipOrigin(dpy,gc,0,0);
    XFreePixmap(dpy,mask);
}
static void expose(void)
{
    if(backing) XCopyArea(dpy,backing,win,gc,0,0,(unsigned int)width,(unsigned int)(height+FOOTER),0,0);
}
static void redraw(void)
{
    char status[256],stats[256],legend[256],item[40];
    struct timeval start,finish;
    double ms;
    int i;
    const char *short_names[]={"","park","water","path","rail","local","tert","main","hwy","svc","lot"};
    XSync(dpy,False);
    gettimeofday(&start,NULL);
    if(backing) XFreePixmap(dpy,backing);
    backing=XCreatePixmap(dpy,win,(unsigned int)width,(unsigned int)(height+FOOTER),
        (unsigned int)DefaultDepth(dpy,DefaultScreen(dpy)));
    XSetForeground(dpy,gc,background);
    XFillRectangle(dpy,backing,gc,0,0,(unsigned int)width,(unsigned int)height);
    if(payload) decode(payload,payload_len,1);
    XCopyArea(dpy,backing,win,gc,0,0,(unsigned int)width,(unsigned int)height,0,0);
    XSync(dpy,False);
    gettimeofday(&finish,NULL);
    ms=(finish.tv_sec-start.tv_sec)*1000.0+(finish.tv_usec-start.tv_usec)/1000.0;
    if(payload) {
        snprintf(status,sizeof status,"%.5f %.5f | %.2f km | %lu B | (c) OpenStreetMap contributors",
            lat,lon,span/1000.0,(unsigned long)payload_len);
        snprintf(stats,sizeof stats,"%.1f ms | lines %lu/%lu | vertices %lu/%lu | labels %lu/%lu",
            ms,shown_lines,lines,shown_vertices,vertices,shown_labels,labels);
        printf("%s\n",stats);
        fflush(stdout);
    } else {
        snprintf(status,sizeof status,"%.140s | R to retry",error_text);
        stats[0]=0;
    }
    legend[0]=0;
    for(i=1;i<=10;i++) {
        snprintf(item,sizeof item,"%d:%s%s ",i%10,short_names[i],SHOWN(i)?"+":"-");
        strcat(legend,item);
    }
    strcat(legend,labels_on?"B:labels+":"B:labels-");
    XSetForeground(dpy,gc,statusbg);
    XFillRectangle(dpy,backing,gc,0,height,(unsigned int)width,FOOTER);
    XSetForeground(dpy,gc,white);
    XDrawString(dpy,backing,gc,6,height+13,status,(int)strlen(status));
    XDrawString(dpy,backing,gc,6,height+29,stats,(int)strlen(stats));
    XDrawString(dpy,backing,gc,6,height+45,legend,(int)strlen(legend));
    XCopyArea(dpy,backing,win,gc,0,height,(unsigned int)width,FOOTER,0,height);
    XFlush(dpy);
}
static void refresh(void)
{
    request(profile);
    redraw();
}
/* Shift the view in projected coordinates; same scale as mapserver.py. */
static void pan(double fx,double fy)
{
    double scale=span/cos(lat*PI/180.0),y;
    y=EARTH*log(tan(PI/4.0+lat*PI/360.0));
    y+=fy*scale*height/width;
    lat=(2.0*atan(exp(y/EARTH))-PI/2.0)*180.0/PI;
    lon+=fx*scale/EARTH*180.0/PI;
    if(lat>MAXLAT) lat=MAXLAT;
    if(lat<-MAXLAT) lat=-MAXLAT;
    while(lon>180.0) lon-=360.0;
    while(lon<-180.0) lon+=360.0;
}
static void zoom(double factor)
{
    span*=factor;
    if(span<10.0) span=10.0;
    if(span>10000000.0) span=10000000.0;
}
static int gui(void)
{
    int i,screen,quit=0,changed,drag=0,sx=0,sy=0;
    XEvent ev,last;
    KeySym key;
    XSizeHints hints;
    dpy=XOpenDisplay(NULL);
    if(!dpy) { fprintf(stderr,"Cannot open X display\n"); return 1; }
    screen=DefaultScreen(dpy);
    ink=BlackPixel(dpy,screen); white=WhitePixel(dpy,screen);
    background=color(colors[0],white);
    statusbg=color("#343c42",ink);
    for(i=1;i<=10;i++) palette[i]=color(colors[i],ink);
    win=XCreateSimpleWindow(dpy,RootWindow(dpy,screen),20,20,(unsigned int)width,
        (unsigned int)(height+FOOTER),0,ink,background);
    XStoreName(dpy,win,"RetroMap 0.3");
    memset(&hints,0,sizeof hints);
    hints.flags=PMinSize|PMaxSize; hints.min_width=160; hints.min_height=120;
    hints.max_width=4096; hints.max_height=4096+FOOTER;
    XSetWMNormalHints(dpy,win,&hints);
    wmdelete=XInternAtom(dpy,"WM_DELETE_WINDOW",False);
    XSetWMProtocols(dpy,win,&wmdelete,1);
    gc=XCreateGC(dpy,win,0,NULL);
    font=XLoadQueryFont(dpy,"fixed");
    if(font) XSetFont(dpy,gc,font->fid);
    XSelectInput(dpy,win,ExposureMask|KeyPressMask|StructureNotifyMask|ButtonPressMask|ButtonReleaseMask);
    XMapWindow(dpy,win);
    refresh();
    while(!quit) {
        XNextEvent(dpy,&ev);
        changed=0;
        switch(ev.type) {
        case Expose: if(ev.xexpose.count==0) expose(); break;
        case ConfigureNotify:
            while(XCheckTypedWindowEvent(dpy,win,ConfigureNotify,&last)) ev=last;
            if(ev.xconfigure.width!=width || ev.xconfigure.height!=height+FOOTER) {
                width=ev.xconfigure.width; height=ev.xconfigure.height-FOOTER;
                if(width<16) width=16;
                if(height<16) height=16;
                changed=1;
            }
            break;
        case KeyPress:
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
                visible^=1U<<i; redraw();
            }
            else if(key==XK_b) { labels_on=!labels_on; redraw(); }
            else if(key==XK_a) { visible=ALL_STYLES; labels_on=1; redraw(); }
            else if(key==XK_space) redraw();
            else if(key==XK_t) {
                if(!strcmp(profile,"X11F")) profile="X11FL";
                else if(!strcmp(profile,"X11FL")) profile="X11F";
                else profile=!strcmp(profile,"X11R")?"X11":"X11R";
                changed=1;
            }
            else if(key==XK_r) changed=1;
            break;
        case ButtonPress:
            if(ev.xbutton.y>=height) break;
            if(ev.xbutton.button==Button4) { zoom(.5); changed=1; }
            else if(ev.xbutton.button==Button5) { zoom(2); changed=1; }
            else if(ev.xbutton.button==Button1) { drag=1; sx=ev.xbutton.x; sy=ev.xbutton.y; }
            break;
        case ButtonRelease:
            if(drag && ev.xbutton.button==Button1) {
                drag=0;
                if(abs(ev.xbutton.x-sx)+abs(ev.xbutton.y-sy)<5)
                    pan((sx-width/2.0)/width,(height/2.0-sy)/height);
                else pan((sx-ev.xbutton.x)/(double)width,(ev.xbutton.y-sy)/(double)height);
                changed=1;
            }
            break;
        case ClientMessage: if((Atom)ev.xclient.data.l[0]==wmdelete) quit=1; break;
        }
        if(changed && !quit) refresh();
    }
    if(backing) XFreePixmap(dpy,backing);
    if(font) XFreeFont(dpy,font);
    XFreeGC(dpy,gc);
    XCloseDisplay(dpy);
    free(payload);
    return 0;
}
#endif

static void usage(const char *name)
{
    fprintf(stderr,"Usage: %s [-h host] [-p port] [-c latitude longitude] [-s metres] [-g width height] [--dump] [--flat] [--legacy] [--hide 23b] [--hgr] [--selftest]\n",name);
}
int main(int argc,char **argv)
{
    int i,dump=0;
#ifdef HEADLESS
    dump=1;
#endif
    for(i=1;i<argc;i++) {
        if(!strcmp(argv[i],"-h") && i+1<argc) host=argv[++i];
        else if(!strcmp(argv[i],"-p") && i+1<argc) port=atoi(argv[++i]);
        else if(!strcmp(argv[i],"-c") && i+2<argc) { lat=atof(argv[++i]); lon=atof(argv[++i]); }
        else if(!strcmp(argv[i],"-s") && i+1<argc) span=atof(argv[++i]);
        else if(!strcmp(argv[i],"-g") && i+2<argc) { width=atoi(argv[++i]); height=atoi(argv[++i]); }
        else if(!strcmp(argv[i],"--dump")) dump=1;
        else if(!strcmp(argv[i],"--flat")) profile=!strcmp(profile,"X11R")?"X11":"X11FL";
        else if(!strcmp(argv[i],"--legacy")) profile=!strcmp(profile,"X11FL")?"X11":"X11R";
        else if(!strcmp(argv[i],"--hide") && i+1<argc) {
            if(!hide_keys(argv[++i])) { usage(argv[0]); return 1; }
        }
        else if(!strcmp(argv[i],"--selftest")) return rotation_selftest();
        else if(!strcmp(argv[i],"--hgr")) { profile="HGR"; width=280; height=192; dump=1; }
        else { usage(argv[0]); return 1; }
    }
    if(!(lat>=-MAXLAT && lat<=MAXLAT && lon>=-180 && lon<=180 && span>=10 && span<=10000000)
        || port<1 || port>65535 || width<16 || width>4096 || height<16 || height>4096) {
        usage(argv[0]); return 1;
    }
    if(dump) {
        if(!request(profile)) { fprintf(stderr,"%s\n",error_text); return 1; }
        printf("%s: %lu bytes, %lu polylines, %lu vertices, %lu labels (%lu angle-coded)\n",
            profile,(unsigned long)payload_len,lines,vertices,labels,rotated);
        printf("Visible: %lu/%lu polylines, %lu/%lu vertices, %lu/%lu labels\n",
            shown_lines,lines,shown_vertices,vertices,shown_labels,labels);
        for(i=1;i<=10;i++) if(class_lines[i])
            printf("  %d %-9s %s %lu lines, %lu vertices\n",i%10,class_names[i],SHOWN(i)?"on ":"off",class_lines[i],class_vertices[i]);
        free(payload);
        return 0;
    }
#ifndef HEADLESS
    return gui();
#else
    return 0;
#endif
}
