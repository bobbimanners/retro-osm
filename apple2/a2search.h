/* Shared A2FIND text UI. Included after the client has defined its
 * text/keyboard, stream, parse_view and camera/map-state helpers.
 * Using a private static function avoids callback overhead on the 6502. */
#ifndef A2SEARCH_H
#define A2SEARCH_H
/* Search in text mode. Use existing buffers for requests/lines, keep just
 * five integer coordinate triples on the software stack. The current graphics
 * are untouched until a result is selected. */
static HIGH int search(void)
{
    int32_t result[5][3];
    uint8_t c,n=0,count,i,row;
    char *q=command+7,*label;
    const char *p,*err="INVALID SEARCH REPLY";
    text_mode(); textclear();
    textline(0,"FIND PLACE OR ADDRESS");
    textline(4,"RETURN SEARCH  ESC CANCEL");
    append(command,"A2FIND ");
    for(;;) {
        q[n]='_'; q[n+1]=0;
        textline(1,q); textline(2,n>=40?q+40:"");
        c=key();
        q[n]=0;
        if(c==27)return 0;
        if(c==13) { if(n)break; }
        else if(c==8 || c==127) { if(n)q[--n]=0; }
        else if(c>=32 && c<=126 && n<76) { q[n++]=(char)c;q[n]=0; }
    }
    q[n++]='\n'; q[n]=0;
    textline(4,"CONNECTING... ESC CANCELS");
    if(!net_open()) { err=net_error;goto bad; }
    textline(4,"SEARCHING... ESC CANCELS");
    if(!net_send((const uint8_t *)command,(uint16_t)(q-command+n))) { err=net_error;goto bad; }
    rxpos=rxlen=0;
    if(!read_header()) { err=net_error?net_error:"NO SEARCH REPLY";goto bad; }
    if(!strncmp(header,"ERR ",4)) { err=header;goto bad; }
    if(strncmp(header,"FOUND ",6)||header[6]<'0'||header[6]>'5'||header[7])goto bad;
    count=(uint8_t)(header[6]-'0');
    textline(4,count?"SELECT A RESULT":"NO MATCHES");
    for(i=0;i<count;i++) {
        if(!read_header())goto bad;
        p=header;
        if(!parse_view(&p,result[i]) || *p!=' ' || !p[1])goto bad;
        /* Reuse the separator and last span digit as the result prefix. */
        label=(char *)p-1;
        label[0]=(char)('1'+i);label[1]=' ';
        row=(uint8_t)(6+i*2);
        textline(row,label);
        if(strlen(label)>40)textline(row+1,label+40);
    }
    net_close();
    textline(18,count?"1-5 SELECT   ESC CANCEL":"ANY KEY: RETURN");
    if(!count) { (void)key();return 0; }
    for(;;) {
        c=key();
        if(c==27 || c=='Q')return 0;
        if(c>='1' && c<'1'+count) {
            i=(uint8_t)(c-'1');
            latitude=result[i][0];longitude=result[i][1];
#ifdef A2_VIEWER
            /* Keep the camera settings and cancel outstanding movement. */
            forward=right=0;
#else
            span=result[i][2];
#endif
            return 1;
        }
    }
bad:
    net_close();
    textline(18,err?err:"SEARCH FAILED");
    if(err && strlen(err)>40)textline(19,err+40);
    textline(21,"ANY KEY: RETURN");
    (void)key();
    return 0;
}
#endif
