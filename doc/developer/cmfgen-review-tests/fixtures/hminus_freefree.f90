! Native free-free opacity and variation entry points. Bound-free cross-sections
! are zeroed below to isolate the independently additive free-free contribution.
program hminus_freefree
 use set_kind_module, only:ldp
 use h0_ff_data, only:log_t_tab,log_nu_tab
 use mod_lev_dis_blk, only:mod_do_lev_dis
 implicit none
 integer,parameter::nd=3,nv=5
 real(ldp)::chibf,chiff,hdkt,twohcsq
 common/constants/chibf,chiff,hdkt,twohcsq
 real(ldp)::t(nd),ne(nd),neutral(1,nd),chi(nd),eta(nd),c0(nd),e0(nd),cp(nd),ep(nd),cm(nd),em(nd)
 real(ldp)::vc(nv,nd),ve(nv,nd),otherc(nv,nd),othere(nv,nd),stim(nd),freq,h,original,temps(9),freqs(7)
 real(ldp)::hn(1,nd),lte(1,nd),logs(1,nd),edges(1),dlog(1,nd),gion
 logical::important(nv),last
 integer::i,j,k,variable,route,mode,checks
 chibf=2.815e-6_ldp;chiff=3.69e-29_ldp;hdkt=4.799243_ldp;twohcsq=1.47449946e-2_ldp
 mod_do_lev_dis=.false.;hn=1;lte=1;logs=0;dlog=0;edges=1000;gion=2;checks=0
 t=[0.3_ldp,0.5_ldp,0.8_ldp];ne=[1e9_ldp,2e10_ldp,3e11_ldp];neutral(1,:)=[3e12_ldp,7e13_ldp,1e15_ldp]
 ! Exercise the real table loader before using its knots for boundary checks.
 freq=.2_ldp;call forward(chi,eta,.false.)
 temps=[exp(log_t_tab(1))*.7_ldp,exp(log_t_tab(1)),exp(log_t_tab(2))*.999_ldp, &
        exp(log_t_tab(2)),exp(log_t_tab(2))*1.001_ldp,.5337_ldp, &
        exp(log_t_tab(size(log_t_tab))),exp(log_t_tab(size(log_t_tab)))*1.3_ldp,3.5_ldp]
 freqs=[exp(log_nu_tab(1))*.7_ldp,exp(log_nu_tab(1)),exp(log_nu_tab(2)),.2_ldp, &
        exp(log_nu_tab(size(log_nu_tab)))*.999_ldp,exp(log_nu_tab(size(log_nu_tab))), &
        exp(log_nu_tab(size(log_nu_tab)))*1.3_ldp]
 do i=1,size(temps)
  t=[temps(i)*.83_ldp,temps(i)*.94_ldp,temps(i)]
  do j=1,size(freqs)
   freq=freqs(j)
   do mode=0,1
    last=mode==1
    call forward(c0,e0,last)
    do route=0,1
     important=route==1;vc=0;ve=0;otherc=0;othere=0
     stim=exp(-hdkt*freq/t)
     call var_op_v10(vc,ve,otherc,othere,hn,lte,logs,dlog,1,lte,edges,1,[1], &
       neutral,logs,dlog,1,1,1,ne,t,stim,important,freq,0.0_ldp,1,.true.,1,2,nv,nd,last)
     if(route==0)then
      if(any(vc/=0).or.any(ve/=0))stop 11
      vc=otherc;ve=othere
     else
      if(any(otherc/=0).or.any(othere/=0))stop 12
     endif
     if(last)then
      if(any(c0(:nd-1)/=0).or.any(e0(:nd-1)/=0))stop 13
      if(any(vc(:,:nd-1)/=0).or.any(ve(:,:nd-1)/=0))stop 14
     endif
     do k=merge(nd,1,last),nd
      do variable=1,3
       select case(variable)
       case(1)
        original=neutral(1,k);h=original*1e-5_ldp
        neutral(1,k)=original+h;call forward(cp,ep,last)
        neutral(1,k)=original-h;call forward(cm,em,last);neutral(1,k)=original
        call close_derivative(vc(2,k),(cp(k)-cm(k))/(2*h))
        call close_derivative(ve(2,k),(ep(k)-em(k))/(2*h))
       case(2)
        original=ne(k);h=original*1e-5_ldp
        ne(k)=original+h;call forward(cp,ep,last)
        ne(k)=original-h;call forward(cm,em,last);ne(k)=original
        call close_derivative(vc(nv-1,k),(cp(k)-cm(k))/(2*h))
        call close_derivative(ve(nv-1,k),(ep(k)-em(k))/(2*h))
       case(3)
        ! At a knot the native temperature interpolation selects the upper cell.
        original=t(k);h=original*1e-5_ldp
        t(k)=original+h;call forward(cp,ep,last)
        t(k)=original+h/2;call forward(cm,em,last);t(k)=original
        call close_derivative(vc(nv,k),(4*cm(k)-cp(k)-3*c0(k))/h)
        call close_derivative(ve(nv,k),(4*em(k)-ep(k)-3*e0(k))/h)
       end select
      enddo
     enddo
    enddo
   enddo
  enddo
 enddo
 ! Zero-density limits remain finite and retain the correct first derivatives.
 t=.5_ldp;freq=.2_ldp;ne=0;neutral=0;vc=0;ve=0;stim=exp(-hdkt*freq/t)
 call var_h0_ff(vc,ve,neutral,ne,t,stim,freq,2,nv,nd,1)
 if(any(vc/=0).or.any(ve/=0))stop 15
 do variable=1,2
  ne=1e10_ldp;neutral=1e13_ldp
  if(variable==1)neutral=0
  if(variable==2)ne=0
  vc=0;ve=0
  call var_h0_ff(vc,ve,neutral,ne,t,stim,freq,2,nv,nd,1)
  if(variable==1)then
   neutral=1;call forward(cp,ep,.false.);neutral=0
   k=2
  else
   ne=1;call forward(cp,ep,.false.);ne=0
   k=nv-1
  endif
  do i=1,nd
   call close_derivative(vc(k,i),cp(i))
   call close_derivative(ve(k,i),ep(i))
  enddo
  vc(k,:)=0;ve(k,:)=0
  if(any(vc/=0).or.any(ve/=0))stop 17
 enddo
 print *, 'PASS H-minus derivative checks',checks
contains
 subroutine forward(c,e,last_depth)
  real(ldp)::c(nd),e(nd)
  logical::last_depth
  c=0;e=0;stim=exp(-hdkt*freq/t)
  call genopaeta_v10(1,c,e,freq,hn,lte,logs,edges,gion,0.0_ldp,1, &
    neutral,logs,1,1,1,ne,t,stim,.true.,nd,last_depth)
 end subroutine
 subroutine close_derivative(actual,expected)
  real(ldp)::actual,expected
  if(abs(actual-expected)>2e-5_ldp*max(abs(actual),abs(expected),1e-290_ldp))then
   print *, 'Derivative mismatch',i,j,k,variable,actual,expected
   stop 16
  endif
  checks=checks+1
 end subroutine
end program
subroutine sub_phot_gen(id,alpha,nu,edge,n,phot_id,dissolution)
 use set_kind_module, only:ldp
 implicit none
 integer::id,n,phot_id
 real(ldp)::alpha(n),nu,edge(n)
 logical::dissolution
 alpha=0
end subroutine
