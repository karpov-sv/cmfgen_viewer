program replay
 use set_kind_module, only:ldp
 implicit none
 real(ldp)::chibf,chiff,hdkt,twohcsq
 common/constants/chibf,chiff,hdkt,twohcsq
 real(ldp)::t(3),ne(3),n(3),e(3),c(3),em(3),b(3),j(3),cool(3),nu
 integer::i
 chibf=2.815e-6_ldp;chiff=3.69e-29_ldp;hdkt=4.799243_ldp;twohcsq=1.47449946e-2_ldp
 ne=[1e9_ldp,2e10_ldp,3e11_ldp];n=[3e12_ldp,7e13_ldp,1e15_ldp];b=2;j=.5_ldp
 do i=1,100
  t=[.08_ldp,.5_ldp,3.5_ldp]*(1+i*.001_ldp);nu=.01_ldp*exp(i*.065_ldp)
  em=exp(-hdkt*nu/t);e=0;c=0;cool=0
  call do_h0_ff(e,c,n,ne,t,em,nu,7,3)
  call do_h0_ff_cool(cool,n,ne,t,b,j,nu,3)
  write(*,'(9ES26.16E3)')c,e,cool
 enddo
end program
