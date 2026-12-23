"""Optional north-up hypsometric tint raster for RetroMap X11.
The request viewport is identical to the MAP compiler; old MAP protocol
and cache are unchanged. No raster libraries are imported for DEM demo.
"""
import math

MAX_GRID=200
MAX_BANDS=12
NODATA=255
SHADE_LEVELS=7
NEUTRAL_SHADE=3
STEPS=(5,10,20,25,50,100,200,250,500,1000,2000,5000)

def quantize(values):
    """Return base, step, band count, and a byte per sample (255=nodata)."""
    valid=[v for v in values if math.isfinite(v) and -12000<=v<=12000]
    if not valid:
        raise ValueError("no DEM coverage in this viewport")
    lo,hi=min(valid),max(valid)
    for step in STEPS:
        base=math.floor(lo/step)*step
        bands=math.floor((hi-base)/step)+1
        if bands<=MAX_BANDS:
            break
    result=bytes(min(bands-1,max(0,math.floor((v-base)/step)))
                 if math.isfinite(v) and -12000<=v<=12000 else NODATA
                 for v in values)
    return base,step,bands,result

def shade_grid(samples,nx,ny,dx,dy,grid):
    """Shade using an extra sample around the viewport, in ground metres.
    Light comes from NW at 45 degrees, with 4x vertical exaggeration.
    Missing neighbours use one-sided gradients instead of artificial cliffs.
    """
    stride=nx+2
    def valid(z):
        return math.isfinite(z) and -12000<=z<=12000
    def slope(a,b,c,d):
        if valid(a) and valid(c):
            return (c-a)/(2*d)
        if valid(c):
            return (c-b)/d
        if valid(a):
            return (b-a)/d
        return 0.0
    flat=math.sqrt(0.5)
    out=bytearray(grid)
    for j in range(ny):
        for i in range(nx):
            k=j*nx+i
            if grid[k]==NODATA:
                continue
            p=(j+1)*stride+i+1
            z=samples[p]
            east=4*slope(samples[p-1],z,samples[p+1],dx)
            north=4*slope(samples[p+stride],z,samples[p-stride],dy)
            light=(flat+0.5*east-0.5*north)/math.sqrt(1+east*east+north*north)
            shade=max(0,min(SHADE_LEVELS-1,round(NEUTRAL_SHADE+16*(light-flat))))
            out[k]=grid[k]*SHADE_LEVELS+shade
    return bytes(out)

def compile_elevation(lat,lon,span,w,h,dem,hillshade=False):
    if not (-85.05112878<=lat<=85.05112878 and -180<=lon<=180 and
            10<=span<=10000000 and 16<=w<=4096 and 16<=h<=4096):
        raise ValueError("invalid ELEV viewport")
    if not dem:
        raise ValueError("no DEM configured; start server with --dem FILE")
    # Match MAP exactly: span is horizontal ground metres at center latitude.
    from mapserver import project
    cx,cy=project(lat,lon)
    ms=span/math.cos(math.radians(lat))
    mx=ms
    my=ms*h/w
    x0,y1=cx-mx/2,cy+my/2
    nx=min(MAX_GRID,max(1,(w+3)//4))
    ny=min(MAX_GRID,max(1,(h+3)//4))
    dx,dy=mx/nx,my/ny
    # A one-cell halo keeps slopes consistent at the viewport edges.
    halo=int(hillshade)
    sx,sy=nx+2*halo,ny+2*halo
    left,top=x0-halo*dx,y1+halo*dy
    if dem=="demo":
        samples=[160+35*math.sin((left+(i+.5)*dx)/1400)*
                  math.cos((top-(j+.5)*dy)/1100)
                  for j in range(sy) for i in range(sx)]
        flag=2
    else:
        try:
            import numpy as np
            import rasterio
            from rasterio.transform import from_origin
            from rasterio.warp import reproject,Resampling
            dst=np.full((sy,sx),np.nan,dtype="float32")
            with rasterio.open(dem) as src:
                reproject(source=rasterio.band(src,1),destination=dst,
                          src_transform=src.transform,src_crs=src.crs,src_nodata=src.nodata,
                          dst_transform=from_origin(left,top,dx,dy),
                          dst_crs="EPSG:3857",dst_nodata=np.nan,resampling=Resampling.bilinear)
            samples=dst.ravel().tolist()
            flag=1
        except ImportError as e:
            raise ValueError("ELEV requires rasterio on the map server") from e
        except Exception as e:
            raise ValueError("DEM sampling: "+str(e)) from e
    if hillshade:
        inner=[samples[(j+1)*sx+i+1] for j in range(ny) for i in range(nx)]
        base,step,bands,grid=quantize(inner)
        coslat=math.cos(math.radians(lat))
        grid=shade_grid(samples,nx,ny,dx*coslat,dy*coslat,grid)
        return f"ELEV2 {nx} {ny} {base} {step} {bands} {flag} {SHADE_LEVELS}\n".encode("ascii")+grid
    base,step,bands,grid=quantize(samples)
    return f"ELEV1 {nx} {ny} {base} {step} {bands} {flag}\n".encode("ascii")+grid
