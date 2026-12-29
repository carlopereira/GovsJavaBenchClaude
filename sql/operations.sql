-- profile
SELECT id,concat_ws('|',name,email,document,phone,city,state,postcode,street,house_no,plan,credit_cents,metadata)
FROM customer WHERE id=$1
-- portfolio
SELECT id,concat_ws('|',name,status,credit_cents,risk)
FROM customer WHERE tenant=($1::bigint % 100) AND id >= $2 ORDER BY id LIMIT 20
-- report
SELECT risk::bigint,concat_ws('|',count(*),sum(credit_cents),sum(revenue))
FROM customer WHERE id BETWEEN $1 AND $2 GROUP BY risk ORDER BY risk
-- issue
INSERT INTO invoice(customer_id,id,due,cents)
VALUES ($1,$2,date '2030-01-01'+($3::bigint%30)::int,1000+$4::bigint%100000)
RETURNING id,cents::text
-- settle
WITH paid AS (
 UPDATE invoice SET paid=true WHERE id=$1 AND NOT paid RETURNING id,cents
)
INSERT INTO receipt SELECT * FROM paid RETURNING invoice_id,cents::text
-- transfer
WITH args AS (SELECT $1::bigint src,$2::bigint dst,$3::bigint tx,$4::bigint amount),
locked AS MATERIALIZED (
 SELECT id,CASE WHEN id=src THEN -amount ELSE amount END delta
 FROM customer,args WHERE id IN(src,dst) ORDER BY id FOR UPDATE OF customer
), posted AS (
 UPDATE customer c SET balance=c.balance+l.delta FROM locked l WHERE c.id=l.id AND (SELECT count(*) FROM locked)=2
 RETURNING c.id,l.delta
)
INSERT INTO ledger SELECT tx,id,delta FROM posted,args RETURNING customer_id,delta::text
-- edit
UPDATE customer SET revision=revision+1,consent=NOT consent WHERE id=$1 RETURNING id,'ok'::text
